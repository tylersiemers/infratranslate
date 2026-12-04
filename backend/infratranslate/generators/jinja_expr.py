"""Translate expression IR to Jinja2 expressions with NSO XPath semantics.

Naming (agreed rules):
- ``$BUNDLE_ID`` -> ``bundle_id`` (top-level Ansible var, lowercased)
- ``/bundle-ethernet/id`` -> ``service.bundle_ethernet.id`` (the NSO service
  instance as one dict, keys snake_cased)

Faithfulness notes:
- XPath ``=`` against a missing node is false, so path comparisons check
  existence first.
- A bare string literal in a boolean context is true when non-empty, so
  ``$X='a' or 'b'`` is always true, and the output says so.
- NSO variables are strings (Python values go through str()), so numeric
  comparisons on variables cast explicitly.
- Anything untranslatable becomes an undefined variable named
  ``UNTRANSLATED_<n>`` so rendering fails loudly instead of guessing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from ..intent.expr import (BoolOp, Cmp, Expr, Func, Guard, Interp, Lit, Num, Path,
                           Unsupported, Var)


def snake(name: str) -> str:
    s = re.sub(r"[^0-9A-Za-z_]", "_", name)
    return s if not s[:1].isdigit() else "_" + s


def var_name(nso_var: str) -> str:
    return snake(nso_var).lower()


def _quote(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


@dataclass
class ExprContext:
    # YANG kind of each service-path step: container/list/leaf/leaf-list, None = unknown.
    step_kinds: Callable[[List[str]], List[Optional[str]]] = lambda steps: [None] * len(steps)
    untranslated: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    confidence: float = 1.0

    def fail(self, source: str, reason: str) -> str:
        self.untranslated.append(f"{source}: {reason}")
        self.confidence = min(self.confidence, 0.3)
        return f"UNTRANSLATED_{len(self.untranslated)}"


class JinjaExpr:
    def __init__(self, ctx: ExprContext):
        self.ctx = ctx

    # ------------------------------------------------------------ paths
    def _path_parts(self, p: Path):
        """Return (names, list_index, leaf_list_tail) or raise ValueError for unsupported shapes."""
        names = [s.name for s in p.steps]
        if any(n in (".", "..") for n in names):
            raise ValueError("relative context steps ('.', '..') are not translated yet")
        kinds = list(self.ctx.step_kinds(names))
        # A step carrying a [predicate] is a list even if the service YANG is unknown.
        kinds = ["list" if (k is None and s.predicates) else k for k, s in zip(kinds, p.steps)]
        if any(k is None for k in kinds):
            self.ctx.confidence = min(self.ctx.confidence, 0.8)
            self.ctx.notes.append(f"{'/'.join(names)}: not found in service YANG; assumed a leaf path")
        leaf_list_tail = kinds[-1] == "leaf-list"
        list_idx = [i for i, k in enumerate(kinds) if k == "list"]
        if len(list_idx) > 1:
            raise ValueError("paths through nested lists are not translated yet")
        if any(s.predicates and i not in list_idx for i, s in enumerate(p.steps)):
            raise ValueError("predicates on non-list steps are not translated yet")
        return names, (list_idx[0] if list_idx else None), leaf_list_tail

    def _attr(self, names: List[str]) -> str:
        return "service" + "".join("." + snake(n) for n in names)

    def _defined_chain(self, names: List[str]) -> str:
        return " and ".join(f"{self._attr(names[:i + 1])} is defined" for i in range(len(names)))

    def _nodeset(self, p: Path) -> Optional[str]:
        """Jinja list of the values a path selects; None for a single-valued leaf path.

        Handles one list step (with [key='value'] predicates) and/or a leaf-list
        at the end; XPath node-set semantics (any match) are kept by callers.
        """
        names, li, ll_tail = self._path_parts(p)
        if li is None:
            if not ll_tail:
                return None
            return f"({self._attr(names)} | default([]) | list)"
        base = self._attr(names[:li + 1])
        expr = f"({base} | default([]))"
        for pred in p.steps[li].predicates:
            if (isinstance(pred, Cmp) and pred.op == "=" and isinstance(pred.left, Path)
                    and not pred.left.absolute and len(pred.left.steps) == 1
                    and isinstance(pred.right, (Lit, Num))):
                val = pred.right.value
                expr += (f" | selectattr({_quote(snake(pred.left.steps[0].name))}, "
                         f"'equalto', {_quote(val) if isinstance(val, str) else val})")
            else:
                raise ValueError("only [key='value'] predicates are translated")
        rest = names[li + 1:]
        if rest:
            attr = _quote(".".join(snake(n) for n in rest))
            # Entries without the node select nothing, as in XPath.
            expr += f" | selectattr({attr}, 'defined') | map(attribute={attr})"
            if ll_tail:
                expr += " | sum(start=[])"
        return expr + " | list"

    # ------------------------------------------------------------ values
    def value(self, e: Expr) -> str:
        try:
            return self._value(e)
        except ValueError as err:
            from ..nso.xpath import to_source
            return self.ctx.fail(to_source(e), str(err))

    def _value(self, e: Expr) -> str:
        if isinstance(e, Var):
            return var_name(e.name)
        if isinstance(e, Lit):
            return _quote(e.value)
        if isinstance(e, Num):
            return str(int(e.value)) if e.value.is_integer() else str(e.value)
        if isinstance(e, Path):
            ns = self._nodeset(e)
            if ns is None:
                return self._attr([s.name for s in e.steps])
            return f"({ns} | first | default(''))"
        if isinstance(e, Func):
            if e.name == "string" and len(e.args) == 1:
                return f"({self._value(e.args[0])} | string)"
            if e.name == "concat":
                return "(" + " ~ ".join(self._value(a) for a in e.args) + ")"
            if e.name == "string-length" and len(e.args) == 1:
                return f"({self._value(e.args[0])} | default('') | string | length)"
            if e.name == "count" and len(e.args) == 1 and isinstance(e.args[0], Path):
                ns = self._nodeset(e.args[0])
                if ns is None:
                    return f"(1 if {self._defined_chain([s.name for s in e.args[0].steps])} else 0)"
                return f"({ns} | length)"
        if isinstance(e, (Cmp, BoolOp)) or (isinstance(e, Func) and e.name in ("not", "true", "false", "contains", "starts-with")):
            return f"(({self._bool(e)}) | string | lower)"
        if isinstance(e, Unsupported):
            raise ValueError(e.reason)
        raise ValueError(f"cannot use {type(e).__name__} as a value")

    def interp(self, it: Interp) -> str:
        out = []
        for part in it.parts:
            if isinstance(part, str):
                out.append(part.replace("{{", "{{ '{{' }}").replace("{%", "{{ '{%' }}"))
            else:
                out.append("{{ " + self.value(part) + " }}")
        return "".join(out)

    # ----------------------------------------------------------- booleans
    def boolean(self, e: Expr) -> str:
        try:
            return self._bool(e)
        except ValueError as err:
            from ..nso.xpath import to_source
            return self.ctx.fail(to_source(e), str(err))

    def guard(self, g: Guard) -> str:
        """Effective condition of a guard, including earlier branches of its chain."""
        parts = [f"not ({self.boolean(p)})" for p in g.negated_priors]
        if g.expr is not None:
            parts.append(self.boolean(g.expr))
        return " and ".join(parts) if parts else "true"

    def _bool(self, e: Expr) -> str:
        if isinstance(e, Lit):
            return "true" if e.value != "" else "false"
        if isinstance(e, Num):
            return "true" if e.value != 0 else "false"
        if isinstance(e, Var):
            return f"({var_name(e.name)} | string | length > 0)"
        if isinstance(e, Path):
            ns = self._nodeset(e)
            if ns is None:
                return f"({self._defined_chain([s.name for s in e.steps])})"
            return f"({ns} | length > 0)"
        if isinstance(e, BoolOp):
            return f"({self._bool(e.left)} {e.op} {self._bool(e.right)})"
        if isinstance(e, Func):
            if e.name == "not" and len(e.args) == 1:
                return f"not {self._bool(e.args[0])}"
            if e.name == "true":
                return "true"
            if e.name == "false":
                return "false"
            if e.name == "string-length":
                return f"({self._value(e)} > 0)"
            if e.name == "count":
                return f"({self._value(e)} > 0)"
            if e.name == "contains" and len(e.args) == 2:
                return f"({self._value(e.args[1])} in ({self._value(e.args[0])} | string))"
            if e.name == "starts-with" and len(e.args) == 2:
                return (f"(({self._value(e.args[0])} | string).startswith("
                        f"{self._value(e.args[1])}))")
            if e.name == "string":
                return f"({self._value(e)} | length > 0)"
        if isinstance(e, Cmp):
            return self._cmp(e)
        if isinstance(e, Unsupported):
            raise ValueError(e.reason)
        raise ValueError(f"cannot use {type(e).__name__} as a condition")

    def _cmp(self, e: Cmp) -> str:
        l, r, op = e.left, e.right, e.op
        # Normalise so a path/var is on the left.
        flip = {"<": ">", ">": "<", "<=": ">=", ">=": "<=", "=": "=", "!=": "!="}
        if isinstance(r, (Path, Var)) and not isinstance(l, (Path, Var)):
            l, r, op = r, l, flip[op]
        jop = "==" if op == "=" else op
        numeric = op in ("<", ">", "<=", ">=") or isinstance(r, Num)
        rv = self._value(r)
        if isinstance(l, Path):
            ns = self._nodeset(l)
            if ns is None:
                lv = self._attr([s.name for s in l.steps])
                lhs = f"({lv} | float)" if numeric else lv
                rhs = f"({rv} | float)" if numeric and not isinstance(r, Num) else rv
                return f"({self._defined_chain([s.name for s in l.steps])} and {lhs} {jop} {rhs})"
            if numeric:
                raise ValueError("numeric comparison on a list path is not translated yet")
            if op == "=":
                return f"({rv} in ({ns} | map('string') | list))"
            return f"({ns} | map('string') | reject('equalto', {rv}) | list | length > 0)"
        if isinstance(l, Var):
            lv = var_name(l.name)
            if numeric:
                return f"(({lv} | float) {jop} ({rv} | float))"
            return f"(({lv} | string) {jop} {rv})"
        # literal vs literal, function results, etc.
        lv = self._value(l)
        if numeric:
            return f"(({lv} | float) {jop} ({rv} | float))"
        return f"({lv} {jop} {rv})"
