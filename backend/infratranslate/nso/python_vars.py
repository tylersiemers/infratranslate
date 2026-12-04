"""Static analysis of NSO service Python: which variables reach which template.

Finds ``v = ncs.template.Variables()``, ``v.add('NAME', expr)`` and
``t.apply('template-name', v)`` with the ``ast`` module (code is never
executed), and classifies each value's source:

- ``service``  : an attribute chain on the service (or a loop over a service list)
- ``constant`` : a literal
- ``computed`` : anything else (kept as a plain input, per the agreed rule)
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set


@dataclass
class VarSource:
    name: str  # NSO variable name as written, e.g. BUNDLE_ID
    kind: str  # service | constant | computed
    expr: str  # Python source of the value
    service_path: Optional[str] = None  # /bundle-ethernet/id, when kind == service
    constant: Optional[str] = None  # str() of the literal, as NSO would see it
    loop_over: Optional[str] = None  # service list path when added inside a for-loop
    file: str = ""
    line: int = 0


@dataclass
class ApplyCall:
    template: str  # literal name, or a regex when the name is an f-string
    is_pattern: bool
    var_names: Set[str]
    in_loop_over: Optional[str]
    file: str
    line: int


@dataclass
class PythonFacts:
    sources: Dict[str, List[VarSource]] = field(default_factory=dict)  # by var name
    applies: List[ApplyCall] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def vars_for_template(self, template: str) -> Optional[Set[str]]:
        """Vars passed to this template, or None if no apply() call names it."""
        found: Optional[Set[str]] = None
        for a in self.applies:
            hit = re.fullmatch(a.template, template) if a.is_pattern else a.template == template
            if hit:
                found = (found or set()) | a.var_names
        return found

    def applies_for(self, template: str) -> List[ApplyCall]:
        return [a for a in self.applies
                if (re.fullmatch(a.template, template) if a.is_pattern else a.template == template)]

    def constants_for(self, var: str) -> Optional[Set[str]]:
        """All values a var can take, if every source is a constant."""
        srcs = self.sources.get(var, [])
        if srcs and all(s.kind == "constant" for s in srcs):
            return {s.constant for s in srcs if s.constant is not None}
        return None


def _attr_chain(node: ast.AST) -> Optional[List[str]]:
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return list(reversed(parts))
    return None


def _to_yang(py_name: str) -> str:
    # NSO's maagic API maps YANG '-' to Python '_'.
    return py_name.replace("_", "-")


def _nso_str(value) -> str:
    # ncs.template.Variables.add() stores str(value); None becomes 'None'.
    return str(value)


class _FuncVisitor(ast.NodeVisitor):
    def __init__(self, facts: PythonFacts, file: str):
        self.facts = facts
        self.file = file
        self.var_objs: Dict[str, Set[str]] = {}  # Variables() object name -> var names
        self.loop_stack: List[tuple] = []  # (loop var name, service path)
        self.service_names: Set[str] = {"service"}

    # cb_create(self, tctx, root, service, proplist) — the 4th arg is the service.
    def visit_FunctionDef(self, node: ast.FunctionDef):
        args = [a.arg for a in node.args.args]
        if node.name.startswith("cb_") and len(args) >= 4:
            self.service_names.add(args[3])
        # Variables() objects are local to the function that builds them.
        saved, self.var_objs = self.var_objs, {}
        self.generic_visit(node)
        self.var_objs = saved

    def visit_Assign(self, node: ast.Assign):
        chain = _attr_chain(node.value.func) if isinstance(node.value, ast.Call) else None
        if chain and chain[-1] == "Variables":
            for t in node.targets:
                if isinstance(t, ast.Name):
                    self.var_objs.setdefault(t.id, set())
        self.generic_visit(node)

    def visit_For(self, node: ast.For):
        chain = _attr_chain(node.iter)
        pushed = False
        if chain and isinstance(node.target, ast.Name):
            sp = self._service_path(chain)
            if sp:
                self.loop_stack.append((node.target.id, sp))
                pushed = True
        self.generic_visit(node)
        if pushed:
            self.loop_stack.pop()

    def _service_path(self, chain: List[str]) -> Optional[str]:
        if chain[0] in self.service_names:
            return "/" + "/".join(_to_yang(p) for p in chain[1:])
        for var, path in reversed(self.loop_stack):
            if chain[0] == var:
                return path + ("/" + "/".join(_to_yang(p) for p in chain[1:]) if chain[1:] else "")
        return None

    def visit_Call(self, node: ast.Call):
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            obj = f.value.id
            if f.attr == "add" and len(node.args) == 2 and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                self.var_objs.setdefault(obj, set()).add(node.args[0].value)
                self._record_source(node.args[0].value, node.args[1], node.lineno)
            elif f.attr == "apply" and node.args:
                self._record_apply(node)
        self.generic_visit(node)

    def _record_source(self, name: str, value: ast.AST, line: int):
        loop = self.loop_stack[-1][1] if self.loop_stack else None
        src = VarSource(name, "computed", ast.unparse(value), file=self.file, line=line,
                        loop_over=loop)
        if isinstance(value, ast.Constant):
            src.kind, src.constant = "constant", _nso_str(value.value)
        else:
            chain = _attr_chain(value)
            sp = self._service_path(chain) if chain else None
            if sp:
                src.kind, src.service_path = "service", sp
        self.facts.sources.setdefault(name, []).append(src)

    def _record_apply(self, node: ast.Call):
        name_node = node.args[0]
        if isinstance(name_node, ast.Constant) and isinstance(name_node.value, str):
            tpl, is_pat = name_node.value, False
        elif isinstance(name_node, ast.JoinedStr):
            tpl = "".join(re.escape(v.value) if isinstance(v, ast.Constant) else ".+"
                          for v in name_node.values)
            is_pat = True
        else:
            tpl, is_pat = ".+", True
        var_names: Set[str] = set()
        if len(node.args) > 1 and isinstance(node.args[1], ast.Name):
            var_names = set(self.var_objs.get(node.args[1].id, set()))
        loop = self.loop_stack[-1][1] if self.loop_stack else None
        self.facts.applies.append(ApplyCall(tpl, is_pat, var_names, loop, self.file, node.lineno))


def analyze_python(python_dir: Path) -> PythonFacts:
    facts = PythonFacts()
    for f in sorted(Path(python_dir).rglob("*.py")):
        if f.name.startswith("._"):
            continue  # macOS AppleDouble metadata, not Python
        try:
            tree = ast.parse(f.read_text(encoding="utf-8", errors="replace"), filename=str(f))
        except SyntaxError as e:
            facts.errors.append(f"{f.name}:{e.lineno}: {e.msg}")
            continue
        except ValueError as e:  # e.g. null bytes: not a text Python file
            facts.errors.append(f"{f.name}: {e}")
            continue
        _FuncVisitor(facts, f.name).visit(tree)
    return facts
