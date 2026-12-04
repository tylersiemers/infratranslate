"""Lazy schema tree over a parsed YANG module.

Only the parts of a large NED that a template touches are ever expanded:
children of a node are computed (with grouping/uses resolution) the first
time they are asked for.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple, Union

from .parser import Stmt

DATA_KEYWORDS = {"container", "list", "leaf", "leaf-list", "anydata", "anyxml"}
TRANSPARENT_KEYWORDS = {"choice", "case"}


def _local(name: str) -> str:
    return name.split(":", 1)[1] if ":" in name else name


class Scope:
    """Lexical scope for groupings and typedefs (RFC 7950 section 5.5)."""

    def __init__(self, stmt: Stmt, parent: Optional["Scope"]):
        self.parent = parent
        self.groupings: Dict[str, Stmt] = {}
        self.typedefs: Dict[str, Stmt] = {}
        for s in stmt.substmts:
            if s.keyword == "grouping" and s.arg:
                self.groupings[s.arg] = s
            elif s.keyword == "typedef" and s.arg:
                self.typedefs[s.arg] = s

    def grouping(self, name: str) -> Optional[Tuple[Stmt, "Scope"]]:
        scope: Optional[Scope] = self
        while scope:
            g = scope.groupings.get(_local(name))
            if g is not None:
                return g, scope
            scope = scope.parent
        return None

    def typedef(self, name: str) -> Optional[Tuple[Stmt, "Scope"]]:
        scope: Optional[Scope] = self
        while scope:
            t = scope.typedefs.get(_local(name))
            if t is not None:
                return t, scope
            scope = scope.parent
        return None


@dataclass
class Unresolved:
    """A 'uses' whose grouping lives in a module we were not given."""

    grouping: str
    line: int


class SchemaNode:
    def __init__(self, stmt: Stmt, scope: Scope, parent: Optional["SchemaNode"],
                 refines: Optional[List[Stmt]] = None):
        self.stmt = stmt
        self.scope = scope
        self.parent = parent
        self.kind = stmt.keyword
        self.name = stmt.arg or ""
        self._refines = refines or []
        self._children: Optional[Dict[str, "SchemaNode"]] = None
        self.unresolved: List[Unresolved] = []
        self.ext: Dict[str, Union[str, bool]] = {}
        for s in list(stmt.substmts) + [x for r in self._refines for x in r.substmts]:
            if s.keyword.startswith("tailf:"):
                self.ext[s.keyword[len("tailf:"):]] = s.arg if s.arg is not None else True

    # ---- identity -------------------------------------------------------
    @property
    def path(self) -> str:
        parts = []
        node: Optional[SchemaNode] = self
        while node and node.kind != "module":
            parts.append(node.name)
            node = node.parent
        return "/" + "/".join(reversed(parts))

    @property
    def keys(self) -> List[str]:
        k = self.stmt.arg_of("key")
        return k.split() if k else []

    def cli(self, annotation: str) -> Union[str, bool, None]:
        """Value of tailf:cli-<annotation>: True for flag form, str for arg, None if absent."""
        return self.ext.get("cli-" + annotation)

    @property
    def cli_name(self) -> str:
        alt = self.ext.get("alt-name")
        return alt if isinstance(alt, str) else self.name

    # ---- type -----------------------------------------------------------
    def base_type(self) -> str:
        """Resolve the leaf's type through typedefs to a built-in type name."""
        t = self.stmt.find("type")
        scope = self.scope
        seen = 0
        while t is not None and seen < 20:
            name = t.arg or ""
            if ":" not in name and _is_builtin(name):
                return name
            td = scope.typedef(name)
            if td is None:
                return _local(name)
            t = td[0].find("type")
            scope = td[1]
            seen += 1
        return "unknown"

    def enum_values(self) -> List[str]:
        """Enumeration values of the leaf's type (first union member that has any)."""
        def from_type(t: Optional[Stmt], scope: Scope, depth: int = 0) -> List[str]:
            if t is None or depth > 20:
                return []
            name = t.arg or ""
            if _local(name) == "enumeration":
                return [e.arg for e in t.find_all("enum") if e.arg]
            if _local(name) == "union":
                for member in t.find_all("type"):
                    vals = from_type(member, scope, depth + 1)
                    if vals:
                        return vals
                return []
            if ":" not in name and _is_builtin(name):
                return []
            td = scope.typedef(name)
            return from_type(td[0].find("type"), td[1], depth + 1) if td else []
        return from_type(self.stmt.find("type"), self.scope)

    # ---- children -------------------------------------------------------
    @property
    def children(self) -> Dict[str, "SchemaNode"]:
        if self._children is None:
            self._children = {}
            body_scope = Scope(self.stmt, self.scope)
            self._expand(self.stmt.substmts, body_scope, self._refine_map())
        return self._children

    def child(self, name: str) -> Optional["SchemaNode"]:
        return self.children.get(_local(name))

    def _refine_map(self) -> Dict[str, List[Stmt]]:
        out: Dict[str, List[Stmt]] = {}
        for r in self._refines:
            for s in r.substmts:
                if s.keyword == "refine" and s.arg:
                    out.setdefault(s.arg, []).append(s)
        return out

    def _expand(self, stmts: List[Stmt], scope: Scope, refines: Dict[str, List[Stmt]]) -> None:
        for s in stmts:
            if s.keyword in DATA_KEYWORDS and s.arg:
                own = refines.get(s.arg, [])
                # Nested refines ("a/b") are passed down to the child.
                nested = {k.split("/", 1)[1]: v for k, v in refines.items()
                          if k.startswith(s.arg + "/")}
                carrier = [Stmt("refine-carrier", None, s.line,
                                [Stmt("refine", k, s.line, sum((x.substmts for x in v), []))
                                 for k, v in nested.items()])] if nested else []
                self._children[s.arg] = SchemaNode(s, scope, self, own + carrier)
            elif s.keyword in TRANSPARENT_KEYWORDS:
                self._expand(s.substmts, Scope(s, scope), refines)
            elif s.keyword == "uses" and s.arg:
                found = scope.grouping(s.arg)
                if found is None:
                    self.unresolved.append(Unresolved(s.arg, s.line))
                    continue
                g, gscope = found
                merged = dict(refines)
                for r in s.find_all("refine"):
                    merged.setdefault(r.arg, []).append(r)
                self._expand(g.substmts, Scope(g, gscope), merged)

    # ---- navigation -----------------------------------------------------
    def walk(self, *names: str) -> Optional["SchemaNode"]:
        node: Optional[SchemaNode] = self
        for n in names:
            if node is None:
                return None
            node = node.child(n)
        return node

    def __repr__(self) -> str:
        return f"<SchemaNode {self.kind} {self.path}>"


_BUILTINS = {
    "binary", "bits", "boolean", "decimal64", "empty", "enumeration", "identityref",
    "instance-identifier", "int8", "int16", "int32", "int64", "leafref", "string",
    "uint8", "uint16", "uint32", "uint64", "union",
}


def _is_builtin(name: str) -> bool:
    return name in _BUILTINS


class ModuleSchema(SchemaNode):
    """Root of a module's data tree."""

    def __init__(self, module: Stmt):
        super().__init__(module, Scope(module, None), None)
        self.namespace = module.arg_of("namespace") or ""
        self.prefix = module.arg_of("prefix") or ""
        rev = module.find("revision")
        self.revision = rev.arg if rev else None

    @property
    def children(self) -> Dict[str, SchemaNode]:
        if self._children is None:
            self._children = {}
            self._expand(self.stmt.substmts, self.scope, {})
        return self._children
