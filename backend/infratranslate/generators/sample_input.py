"""Generate a sample JSON input for a generated Jinja template.

The sample aims to render meaningful config, not just avoid errors. Values
are chosen in this order:

1. constants the service Python sets (what NSO actually receives)
2. values that satisfy the template's conditions ($X='v' -> X = v)
3. typed placeholders from the service YANG (enum values, integers, ...)
4. name-based placeholders (addresses, masks, descriptions, ...)

Service paths become a nested ``service`` dict; list steps with
[key='value'] predicates get a matching entry. Where branches exclude each
other, the first branch in the template wins.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from ..intent.expr import BoolOp, Cmp, Expr, Func, Lit, Num, Path, Var
from ..nso.python_vars import PythonFacts
from ..nso.service_model import ServiceModel
from ..yang.schema import SchemaNode
from .jinja_expr import snake, var_name

INT_TYPES = {"int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64",
             "decimal64"}


def placeholder(name: str, node: Optional[SchemaNode] = None) -> Any:
    """A realistic value for a leaf, from its YANG type and then its name."""
    if node is not None:
        t = node.base_type()
        if t in INT_TYPES:
            return 65000 if _looks_like_asn(name) else 10
        if t in ("boolean", "empty"):
            return True
        enums = node.enum_values()
        if enums:
            return enums[0]
    n = name.lower().replace("_", "-")
    words = set(n.split("-"))
    if words & {"descr", "description", "desc", "descrip", "comment", "remark"}:
        return "example description"
    if words & {"mask", "netmask", "wildcard"}:
        return "255.255.255.0"
    if words & {"ipv6", "v6"}:
        return "2001:db8::1"
    if words & {"ip", "ipv4", "address", "addr", "neighbor", "peer", "gateway", "forwarding",
                "nexthop", "next", "loopback0"} or "next-hop" in n:
        return "192.0.2.1"
    if n == "rd" or words & {"distinguisher", "rt"} or "route-target" in n:
        return "65000:1"
    if _looks_like_asn(n):
        return 65000
    if words & {"vlan", "vid"}:
        return 100
    if words & {"device", "hostname", "host"} or n == "devicename":
        return "router1"
    if words & {"interface", "int", "port", "intf"} and words & {"name", "id"}:
        return "0/0/0/0"
    if words & {"id", "number", "num", "bundle", "channel"}:
        return 10
    return f"example-{n}"


def _looks_like_asn(n: str) -> bool:
    n = n.lower().replace("_", "-")
    return n in ("as", "asn", "remote-as", "local-as", "bgp-as", "as-number") or n.endswith("-asn")


class SampleBuilder:
    def __init__(self, facts: PythonFacts, service: Optional[ServiceModel]):
        self.facts = facts
        self.service = service
        self.var_hint: Dict[str, Any] = {}
        self.var_avoid: Dict[str, Set[str]] = {}
        self.vars_seen: List[str] = []
        self.svc: Dict[str, Any] = {}
        self.var_leaf: Dict[str, SchemaNode] = {}  # NED leaf a var fills directly

    # ------------------------------------------------------------ hints
    def visit(self, e: Optional[Expr], positive: bool = True) -> None:
        if e is None:
            return
        if isinstance(e, Var):
            self._see(e.name)
            if positive:
                self.var_hint.setdefault(e.name, None)
        elif isinstance(e, Path):
            if positive:
                self.ensure(e)
        elif isinstance(e, BoolOp):
            if e.op == "and" or not positive:
                self.visit(e.left, positive)
                self.visit(e.right, positive)
            else:  # 'or': satisfying the left side is enough
                self.visit(e.left, positive)
        elif isinstance(e, Func):
            if e.name == "not" and e.args:
                self.visit(e.args[0], not positive)
            else:
                for a in e.args:
                    self.visit(a, True)
        elif isinstance(e, Cmp):
            self._cmp(e, positive)

    def _cmp(self, e: Cmp, positive: bool) -> None:
        l, r, op = e.left, e.right, e.op
        if isinstance(r, (Var, Path)) and not isinstance(l, (Var, Path)):
            l, r = r, l
            op = {"<": ">", ">": "<", "<=": ">=", ">=": "<="}.get(op, op)
        want_equal = (op == "=") == positive
        lit = r.value if isinstance(r, (Lit, Num)) else None
        if isinstance(lit, float) and lit.is_integer():
            lit = int(lit)
        if op in ("<", ">", "<=", ">=") and isinstance(lit, (int, float)):
            target = lit + 1 if (op in (">", ">=")) == positive else lit - 1
            if isinstance(l, Var):
                self._see(l.name)
                self.var_hint.setdefault(l.name, target)
            elif isinstance(l, Path):
                self.ensure(l, target)
            return
        if isinstance(l, Var):
            self._see(l.name)
            if lit is not None and want_equal:
                if self.var_hint.get(l.name) is None:
                    self.var_hint[l.name] = lit
            elif lit is not None:
                self.var_avoid.setdefault(l.name, set()).add(str(lit))
        elif isinstance(l, Path):
            if want_equal and lit is not None:
                self.ensure(l, lit)
            elif positive:
                self.ensure(l)
        else:
            self.visit(l, True)
            self.visit(r, True)

    def _see(self, name: str) -> None:
        if name not in self.vars_seen:
            self.vars_seen.append(name)

    # ---------------------------------------------------- service dict
    def _schema_child(self, node: Optional[SchemaNode], name: str) -> Optional[SchemaNode]:
        return node.child(name) if node is not None else None

    def ensure(self, p: Path, value: Any = None) -> None:
        """Make sure the service dict selects something at path p (with value, if given)."""
        steps = [s for s in p.steps if s.name not in (".", "..")]
        if not steps:
            return
        node_schema = self.service.root if self.service else None
        cur: Any = self.svc
        for i, step in enumerate(steps):
            last = i == len(steps) - 1
            key = snake(step.name)
            sch = self._schema_child(node_schema, step.name)
            kind = sch.kind if sch is not None else ("list" if step.predicates else None)
            if kind == "list":
                entries = cur.setdefault(key, [])
                if not isinstance(entries, list):
                    return
                want = self._pred_values(step.predicates)
                entry = next((x for x in entries
                              if all(x.get(k) == v for k, v in want.items())), None)
                if entry is None:
                    entry = dict(want)
                    if sch is not None:
                        for k in sch.keys:
                            if snake(k) not in entry:
                                entry[snake(k)] = placeholder(k, sch.child(k))
                    entries.append(entry)
                cur, node_schema = entry, sch
                if last:
                    return
            elif kind == "leaf-list":
                vals = cur.setdefault(key, [])
                if isinstance(vals, list):
                    v = value if value is not None else placeholder(step.name, sch)
                    if v not in vals:
                        vals.append(v)
                return
            elif last:
                if value is not None:
                    cur[key] = value
                elif key not in cur:
                    cur[key] = placeholder(step.name, sch)
                return
            else:  # container, or unknown intermediate step
                nxt = cur.setdefault(key, {})
                if not isinstance(nxt, dict):
                    return
                cur, node_schema = nxt, sch

    def _pred_values(self, preds) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for pr in preds:
            if (isinstance(pr, Cmp) and pr.op == "=" and isinstance(pr.left, Path)
                    and len(pr.left.steps) == 1 and isinstance(pr.right, (Lit, Num))):
                v = pr.right.value
                out[snake(pr.left.steps[0].name)] = int(v) if isinstance(v, float) and v.is_integer() else v
        return out

    # ------------------------------------------------------------ result
    def var_value(self, name: str) -> Any:
        srcs = self.facts.sources.get(name, [])
        consts = [s.constant for s in srcs if s.kind == "constant" and s.constant is not None]
        if consts and all(s.kind == "constant" for s in srcs):
            # What NSO actually gets, even if a condition expects otherwise. Prefer a
            # non-empty value: '' is usually an initial default overwritten later.
            return next((c for c in consts if c != ""), consts[0])
        hint = self.var_hint.get(name)
        avoid = self.var_avoid.get(name, set())
        if hint is not None and str(hint) not in avoid:
            return hint
        for s in srcs:
            if s.service_path and self.service and self.service.root is not None:
                steps = [x for x in s.service_path.strip("/").split("/") if x]
                node = self.service.resolve(steps)[-1] if steps else None
                if node is not None and node.kind in ("leaf", "leaf-list"):
                    v = placeholder(node.name, node)
                    if str(v) not in avoid:
                        return v
        for s in srcs:  # common NSO idioms for splitting "a.b.c.d/len"
            if s.kind == "computed":
                compact = s.expr.replace(" ", "").replace('"', "'")
                if "split('/')[1]" in compact:
                    return 24
                if "split('/')[0]" in compact:
                    return "192.0.2.1"
        leaf = self.var_leaf.get(name)
        v = placeholder(leaf.name if leaf is not None else name, leaf) if leaf is not None else None
        if v is None or (isinstance(v, str) and v.startswith("example-")):
            v = placeholder(name)  # the var's own name may say more than the leaf's
        return v if str(v) not in avoid else f"{v}-1"

    def build(self, used_vars: Iterable[str]) -> Dict[str, Any]:
        order = list(self.vars_seen) + [v for v in used_vars if v not in self.vars_seen]
        out: Dict[str, Any] = {var_name(v): self.var_value(v) for v in order if v in set(used_vars)}
        if self.svc:
            out["service"] = self.svc
        return out


def build_sample(exprs_in_order: Iterable[Expr], value_exprs: Iterable[Expr],
                 used_vars: Iterable[str], facts: PythonFacts,
                 service: Optional[ServiceModel]) -> Dict[str, Any]:
    b = SampleBuilder(facts, service)
    for e in exprs_in_order:
        b.visit(e)
    for e, leaf in value_exprs:
        b.visit(e)
        if isinstance(e, Var) and leaf is not None:
            b.var_leaf.setdefault(e.name, leaf)
    return b.build(list(used_vars))
