"""Parser for the XPath 1.0 subset used in NSO config templates.

Covers location paths with predicates, $variables, literals, numbers,
= != < > <= >=, and/or, parentheses and function calls. Anything outside the
subset becomes ``Unsupported`` so it is reported, never silently guessed.
"""

from __future__ import annotations

import re
from typing import List, Tuple

from ..intent.expr import (BoolOp, Cmp, Expr, Func, Interp, Lit, Num, Path, Step,
                           Unsupported, Var)

SUPPORTED_FUNCS = {"not", "string-length", "string", "count", "contains", "starts-with",
                   "concat", "true", "false"}


class XPathSyntaxError(ValueError):
    pass


_TOK = re.compile(r"""
    (?P<ws>\s+)
  | (?P<str>"[^"]*"|'[^']*')
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<var>\$[A-Za-z_][\w.-]*)
  | (?P<op>!=|<=|>=|=|<|>|\(|\)|\[|\]|,|\.\.|\.|//|/|\*|\|)
  | (?P<name>[A-Za-z_][\w.-]*(?::[A-Za-z_][\w.-]*)?)
""", re.VERBOSE)


def _tokenize(src: str) -> List[Tuple[str, str]]:
    out, pos = [], 0
    while pos < len(src):
        m = _TOK.match(src, pos)
        if not m:
            raise XPathSyntaxError(f"unexpected {src[pos:]!r} in {src!r}")
        if m.lastgroup != "ws":
            out.append((m.lastgroup, m.group(m.lastgroup)))
        pos = m.end()
    return out


class _Parser:
    def __init__(self, src: str):
        self.src = src
        self.toks = _tokenize(src)
        self.i = 0

    # helpers
    def peek(self, k: int = 0) -> Tuple[str, str]:
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else ("eof", "")

    def take(self) -> Tuple[str, str]:
        t = self.peek()
        self.i += 1
        return t

    def expect(self, val: str) -> None:
        t = self.take()
        if t[1] != val:
            raise XPathSyntaxError(f"expected {val!r}, got {t[1]!r} in {self.src!r}")

    def at_op_word(self, word: str) -> bool:
        return self.peek() == ("name", word)

    # grammar
    def parse(self) -> Expr:
        e = self.or_expr()
        if self.peek()[0] != "eof":
            raise XPathSyntaxError(f"trailing {self.peek()[1]!r} in {self.src!r}")
        return e

    def or_expr(self) -> Expr:
        e = self.and_expr()
        while self.at_op_word("or"):
            self.take()
            e = BoolOp("or", e, self.and_expr())
        return e

    def and_expr(self) -> Expr:
        e = self.eq_expr()
        while self.at_op_word("and"):
            self.take()
            e = BoolOp("and", e, self.eq_expr())
        return e

    def eq_expr(self) -> Expr:
        e = self.rel_expr()
        while self.peek()[1] in ("=", "!="):
            op = self.take()[1]
            e = Cmp(op, e, self.rel_expr())
        return e

    def rel_expr(self) -> Expr:
        e = self.primary()
        while self.peek()[1] in ("<", ">", "<=", ">="):
            op = self.take()[1]
            e = Cmp(op, e, self.primary())
        return e

    def primary(self) -> Expr:
        kind, val = self.peek()
        if kind == "str":
            self.take()
            return Lit(val[1:-1])
        if kind == "num":
            self.take()
            return Num(float(val))
        if kind == "var":
            self.take()
            return Var(val[1:])
        if val == "(":
            self.take()
            e = self.or_expr()
            self.expect(")")
            return e
        if kind == "name" and self.peek(1)[1] == "(":
            return self.func()
        if kind == "name" or val in ("/", ".", "..", "//", "*"):
            return self.path()
        raise XPathSyntaxError(f"unexpected {val!r} in {self.src!r}")

    def func(self) -> Expr:
        name = self.take()[1]
        self.expect("(")
        args = []
        if self.peek()[1] != ")":
            args.append(self.or_expr())
            while self.peek()[1] == ",":
                self.take()
                args.append(self.or_expr())
        self.expect(")")
        if name not in SUPPORTED_FUNCS:
            return Unsupported(f"{name}(...)", f"XPath function {name}() is not translated yet")
        return Func(name, tuple(args))

    def path(self) -> Expr:
        absolute = False
        if self.peek()[1] == "//":
            raise XPathSyntaxError(f"'//' (descendant axis) not supported in {self.src!r}")
        if self.peek()[1] == "/":
            self.take()
            absolute = True
        steps = [self.step()]
        while self.peek()[1] == "/":
            self.take()
            steps.append(self.step())
        return Path(absolute, tuple(steps))

    def step(self) -> Step:
        kind, val = self.take()
        if val in (".", ".."):
            return Step(val)
        if val == "*":
            raise XPathSyntaxError(f"wildcard step not supported in {self.src!r}")
        if kind != "name":
            raise XPathSyntaxError(f"expected node name, got {val!r} in {self.src!r}")
        name = val.split(":", 1)[-1]
        preds = []
        while self.peek()[1] == "[":
            self.take()
            preds.append(self.or_expr())
            self.expect("]")
        return Step(name, tuple(preds))


def parse_xpath(src: str) -> Expr:
    """Parse one XPath expression (the text between { and })."""
    try:
        return _Parser(src.strip()).parse()
    except XPathSyntaxError as e:
        return Unsupported(src, str(e))


def parse_interp(text: str) -> Interp:
    """Split template text into literal parts and {expr} parts."""
    parts: list = []
    pos = 0
    for m in re.finditer(r"\{([^{}]*)\}", text):
        if m.start() > pos:
            parts.append(text[pos:m.start()])
        parts.append(parse_xpath(m.group(1)))
        pos = m.end()
    if pos < len(text):
        parts.append(text[pos:])
    return Interp(tuple(parts))


def to_source(e: Expr) -> str:
    """Render IR back to XPath text (for reports and suggested fixes)."""
    if isinstance(e, Lit):
        q = "'" if "'" not in e.value else '"'
        return f"{q}{e.value}{q}"
    if isinstance(e, Num):
        return str(int(e.value)) if e.value.is_integer() else str(e.value)
    if isinstance(e, Var):
        return "$" + e.name
    if isinstance(e, Path):
        steps = "/".join(s.name + "".join(f"[{to_source(p)}]" for p in s.predicates)
                         for s in e.steps)
        return ("/" if e.absolute else "") + steps
    if isinstance(e, Cmp):
        return f"{to_source(e.left)}{e.op}{to_source(e.right)}"
    if isinstance(e, BoolOp):
        return f"{to_source(e.left)} {e.op} {to_source(e.right)}"
    if isinstance(e, Func):
        return f"{e.name}({', '.join(to_source(a) for a in e.args)})"
    if isinstance(e, Unsupported):
        return e.source
    raise TypeError(e)
