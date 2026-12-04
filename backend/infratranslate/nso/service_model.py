"""Locate the service node (the one with ncs:servicepoint) in a service YANG."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from ..yang.parser import Stmt, parse_file
from ..yang.schema import ModuleSchema, Scope, SchemaNode


class ServiceModel:
    def __init__(self, module: ModuleSchema, root: Optional[SchemaNode], file: str):
        self.module = module
        self.root = root
        self.file = file

    @property
    def name(self) -> Optional[str]:
        return self.root.name if self.root else None

    def resolve(self, steps: List[str]) -> List[Optional[SchemaNode]]:
        """Schema node for each step of an absolute service path (None if unknown)."""
        out: List[Optional[SchemaNode]] = []
        node = self.root
        for s in steps:
            node = node.child(s) if node is not None else None
            out.append(node)
        return out

    def step_kinds(self, steps: List[str]) -> List[Optional[str]]:
        """YANG kind of each step (container/list/leaf/leaf-list), None if unknown."""
        return [None if n is None else n.kind for n in self.resolve(steps)]


def _find_servicepoint(stmt: Stmt, chain: List[Stmt]) -> Optional[List[Stmt]]:
    for s in stmt.substmts:
        if s.keyword.endswith(":servicepoint") and stmt.keyword in ("list", "container"):
            return chain + [stmt]
        found = _find_servicepoint(s, chain + [stmt])
        if found:
            return found
    return None


def load_service_model(yang_file: Path) -> ServiceModel:
    module_stmt = parse_file(yang_file)
    module = ModuleSchema(module_stmt)
    chain = _find_servicepoint(module_stmt, [])
    root = None
    if chain:
        # Build scopes along the lexical chain so groupings inside resolve.
        scope = module.scope
        for s in chain[1:-1]:
            scope = Scope(s, scope)
        root = SchemaNode(chain[-1], scope, module)
    return ServiceModel(module, root, str(yang_file))
