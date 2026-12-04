"""Generator-neutral expression IR.

NSO XPath is parsed into these nodes; each output generator (Jinja today)
decides how to express them. Nodes keep XPath semantics, not a cleaned-up
"intended" meaning: translation must preserve what NSO actually does.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple, Union


@dataclass(frozen=True)
class Lit:
    value: str


@dataclass(frozen=True)
class Num:
    value: float


@dataclass(frozen=True)
class Var:
    """$NAME set by the service's Python code (ncs.template.Variables)."""

    name: str


@dataclass(frozen=True)
class Step:
    name: str  # node name, or ".." / "."
    predicates: Tuple["Expr", ...] = ()


@dataclass(frozen=True)
class Path:
    """Location path evaluated against the service instance."""

    absolute: bool
    steps: Tuple[Step, ...]


@dataclass(frozen=True)
class Cmp:
    op: str  # = != < > <= >=
    left: "Expr"
    right: "Expr"


@dataclass(frozen=True)
class BoolOp:
    op: str  # and | or
    left: "Expr"
    right: "Expr"


@dataclass(frozen=True)
class Func:
    name: str
    args: Tuple["Expr", ...]


@dataclass(frozen=True)
class Unsupported:
    """An expression we can parse but not translate faithfully."""

    source: str
    reason: str


Expr = Union[Lit, Num, Var, Path, Cmp, BoolOp, Func, Unsupported]


@dataclass(frozen=True)
class Interp:
    """Text with embedded expressions, e.g. 'NNI to {$X} - BE{$Y}'."""

    parts: Tuple[Union[str, Expr], ...]

    @property
    def is_single_expr(self) -> bool:
        return len(self.parts) == 1 and not isinstance(self.parts[0], str)

    @property
    def is_literal(self) -> bool:
        return all(isinstance(p, str) for p in self.parts)

    def literal(self) -> str:
        return "".join(p for p in self.parts if isinstance(p, str))


def walk(e: Expr):
    """Yield e and all sub-expressions."""
    yield e
    if isinstance(e, (Cmp, BoolOp)):
        yield from walk(e.left)
        yield from walk(e.right)
    elif isinstance(e, Func):
        for a in e.args:
            yield from walk(a)
    elif isinstance(e, Path):
        for s in e.steps:
            for p in s.predicates:
                yield from walk(p)


def vars_in(e: Expr) -> List[str]:
    return [x.name for x in walk(e) if isinstance(x, Var)]


def paths_in(e: Expr) -> List[Path]:
    return [x for x in walk(e) if isinstance(x, Path)]


@dataclass
class Guard:
    """A condition from <?if?>/<?elif?>/<?else?> or a when= attribute.

    ``branch_of`` links else/elif guards to their <?if?> so generators can
    emit if/elif/else instead of repeating negated conditions.
    """

    expr: Optional[Expr]  # None for <?else?>
    source: str
    origin: str  # "if" | "elif" | "else" | "when" | "value-exists"
    chain_id: Optional[int] = None  # shared by the branches of one <?if?> chain
    branch: int = 0  # 0 for if/when, 1.. for elif/else in order
    negated_priors: List[Expr] = field(default_factory=list)  # earlier branches' tests

    def key(self) -> tuple:
        return (self.chain_id, self.branch, self.source, self.origin)
