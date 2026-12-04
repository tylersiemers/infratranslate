"""Checks on NSO templates that matter for a migration.

Translation stays faithful to NSO (agreed rule A); these findings explain
where NSO's actual behavior probably differs from the author's intent, and
offer the corrected expression.
"""

from __future__ import annotations

from typing import Iterator, List, Set, Tuple

from ..findings import Finding
from ..intent.expr import BoolOp, Cmp, Expr, Lit, Var, walk
from .python_vars import PythonFacts
from .template import InstanceNode, ParsedTemplate
from .xpath import to_source


def _exprs(pt: ParsedTemplate) -> Iterator[Tuple[Expr, int, str]]:
    """Every expression in the template: (expr, line, origin)."""
    seen: Set[int] = set()

    def from_node(n: InstanceNode):
        for g in n.guards:
            if id(g) not in seen and g.expr is not None:
                seen.add(id(g))
                yield g.expr, n.line, g.origin
        if n.value is not None:
            for p in n.value.parts:
                if not isinstance(p, str):
                    yield p, n.line, "value"
        for c in n.children:
            yield from from_node(c)

    for d in pt.devices:
        for nodes in d.roots.values():
            for n in nodes:
                yield from from_node(n)


def lint_template(pt: ParsedTemplate, facts: PythonFacts) -> List[Finding]:
    out: List[Finding] = []
    reported: Set[Tuple[str, str]] = set()

    def add(f: Finding):
        key = (f.rule, f.nso_source)
        if key not in reported:
            reported.add(key)
            out.append(f)

    used_vars: Set[str] = set()
    for expr, line, origin in _exprs(pt):
        for e in walk(expr):
            if isinstance(e, Var):
                used_vars.add(e.name)
            # NSO001: literal operand of and/or is a constant.
            if isinstance(e, BoolOp):
                for side in (e.left, e.right):
                    if isinstance(side, Lit):
                        always = "true" if side.value else "false"
                        sugg = None
                        other = e.right if side is e.left else e.left
                        if (e.op == "or" and isinstance(other, Cmp) and other.op == "="
                                and isinstance(other.left, Var)):
                            v = to_source(other.left)
                            sugg = f"{v}={to_source(other.right)} or {v}={to_source(side)}"
                        add(Finding(
                            "NSO001", "high", pt.name,
                            f"'{to_source(e)}': the bare string {to_source(side)} is always "
                            f"{always} in XPath, so this condition is always {always if e.op == 'or' else 'decided by the other side'}. "
                            "Translated as NSO evaluates it.", line, to_source(e), sugg))
            # NSO002 / NSO003: compare a var with a literal Python never assigns.
            if isinstance(e, Cmp) and e.op in ("=", "!=") and isinstance(e.left, Var) \
                    and isinstance(e.right, Lit):
                consts = facts.constants_for(e.left.name)
                lit = e.right.value
                if consts is not None and lit not in consts:
                    ci = [c for c in consts if c.lower() == lit.lower()]
                    if ci:
                        add(Finding(
                            "NSO002", "high", pt.name,
                            f"${e.left.name} is compared with '{lit}' but the Python only sets it "
                            f"to {sorted(consts)}; XPath comparison is case-sensitive, so this "
                            f"never matches.", line, to_source(e),
                            f"${e.left.name}='{ci[0]}'"))
                    else:
                        add(Finding(
                            "NSO003", "medium", pt.name,
                            f"${e.left.name} is compared with '{lit}' but the Python only sets it "
                            f"to {sorted(consts)}.", line, to_source(e)))
                if lit == "None":
                    add(Finding(
                        "NSO004", "medium", pt.name,
                        f"'{to_source(e)}' tests for Python None (NSO stores str(None) = 'None'). "
                        f"Translated faithfully: Ansible callers must pass the string 'None' to "
                        f"get the same result.", line, to_source(e),
                        f"{e.left.name.lower()} is none (after changing callers)"))

    # NSO010: template uses variables no apply() call provides.
    provided = facts.vars_for_template(pt.name)
    if provided is None:
        if used_vars:
            add(Finding("NSO011", "medium", pt.name,
                        "No template.apply() call for this template was found in the package "
                        f"Python; cannot confirm where {sorted(used_vars)} come from."))
    else:
        missing = sorted(used_vars - provided)
        if missing:
            add(Finding("NSO010", "high", pt.name,
                        f"Variables {missing} are used here but not added to the Variables "
                        "object passed to apply(); NSO would fail or render them empty."))

    # NSO020: tags="replace" semantics need replace-capable config push.
    def count_tags(nodes: List[InstanceNode], tag: str) -> int:
        return sum((n.tags == tag) + count_tags(n.children, tag) for n in nodes)

    roots = [n for d in pt.devices for ns in d.roots.values() for n in ns]
    n_replace = count_tags(roots, "replace")
    if n_replace:
        add(Finding("NSO020", "info", pt.name,
                    f'{n_replace} element(s) use tags="replace": NSO makes those subtrees match '
                    "exactly, removing anything else configured there. Plain CLI lines only add. "
                    "Use a replace-capable push (e.g. cli_config with replace, or "
                    "*_config with replace: block) for those blocks."))

    # NSO030: the template is applied inside a Python loop.
    for a in facts.applies_for(pt.name):
        if a.in_loop_over:
            add(Finding("NSO030", "info", pt.name,
                        f"Applied once per entry of {a.in_loop_over} ({a.file}:{a.line}); render "
                        "this template in a loop over that list.", a.line, a.in_loop_over))

    # Template-structure issues (unsupported PIs etc.).
    for iss in pt.issues:
        sev = "high" if iss.kind == "unsupported-pi" else "medium"
        add(Finding("NSO040", sev, pt.name, iss.message, iss.line, iss.source))
    return out
