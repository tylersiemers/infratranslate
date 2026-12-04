"""Tolerant YANG statement parser.

Parses YANG (RFC 7950 section 6) into a generic statement tree without
resolving imports. Unknown extension statements such as ``tailf:cli-*`` are
kept as ordinary statements, which is what lets us read Cisco NED YANG
without the NSO-only modules it imports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, List, Optional


class YangSyntaxError(ValueError):
    pass


@dataclass
class Stmt:
    keyword: str
    arg: Optional[str]
    line: int
    substmts: List["Stmt"] = field(default_factory=list)

    def find(self, keyword: str) -> Optional["Stmt"]:
        for s in self.substmts:
            if s.keyword == keyword:
                return s
        return None

    def find_all(self, keyword: str) -> List["Stmt"]:
        return [s for s in self.substmts if s.keyword == keyword]

    def arg_of(self, keyword: str) -> Optional[str]:
        s = self.find(keyword)
        return s.arg if s else None


_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<lcomment>//[^\n]*)
  | (?P<bcomment>/\*.*?\*/)
  | (?P<dq>"(?:\\.|[^"\\])*")
  | (?P<sq>'[^']*')
  | (?P<punct>[{};+])
  | (?P<word>[^\s{};"']+)
    """,
    re.VERBOSE | re.DOTALL,
)

_DQ_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}


def _unescape_dq(body: str) -> str:
    return re.sub(r"\\(.)", lambda m: _DQ_ESCAPES.get(m.group(1), "\\" + m.group(1)), body)


def _tokens(text: str) -> Iterator[tuple]:
    """Yield (kind, value, line). kind is 'str', 'word' or a punctuation char."""
    pos, line, n = 0, 1, len(text)
    while pos < n:
        m = _TOKEN.match(text, pos)
        if not m:
            raise YangSyntaxError(f"line {line}: unexpected character {text[pos]!r}")
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "dq":
            yield ("str", _unescape_dq(val[1:-1]), line)
        elif kind == "sq":
            yield ("str", val[1:-1], line)
        elif kind == "punct":
            yield (val, val, line)
        elif kind == "word":
            # A '//' or '/*' inside an unquoted word starts a comment in YANG,
            # but NED XPath args like /a/b are quoted, so plain words are safe.
            yield ("word", val, line)
        line += val.count("\n")
        pos = m.end()


def parse(text: str) -> List[Stmt]:
    """Parse YANG text into top-level statements (normally one module)."""
    toks = list(_tokens(text))
    i = 0

    def parse_block(depth: int) -> List[Stmt]:
        nonlocal i
        out: List[Stmt] = []
        while i < len(toks):
            kind, val, line = toks[i]
            if kind == "}":
                if depth == 0:
                    raise YangSyntaxError(f"line {line}: unbalanced '}}'")
                i += 1
                return out
            if kind not in ("word", "str"):
                raise YangSyntaxError(f"line {line}: expected keyword, got {val!r}")
            keyword = val
            i += 1
            arg = None
            # Argument: one word, or one or more strings joined with '+'.
            # A bare '+' is itself a valid unquoted argument (e.g. "enum +;").
            if i < len(toks) and toks[i][0] in ("word", "str", "+"):
                arg = toks[i][1]
                i += 1
                while i + 1 < len(toks) and toks[i][0] == "+" and toks[i + 1][0] == "str":
                    arg += toks[i + 1][1]
                    i += 2
            if i >= len(toks):
                raise YangSyntaxError(f"line {line}: unexpected end of input after {keyword}")
            kind2, _, line2 = toks[i]
            stmt = Stmt(keyword, arg, line)
            if kind2 == ";":
                i += 1
            elif kind2 == "{":
                i += 1
                stmt.substmts = parse_block(depth + 1)
            else:
                raise YangSyntaxError(f"line {line2}: expected ';' or '{{' after {keyword}")
            out.append(stmt)
        if depth != 0:
            raise YangSyntaxError("unexpected end of input: missing '}'")
        return out

    return parse_block(0)


def parse_file(path: Path) -> Stmt:
    stmts = parse(Path(path).read_text(encoding="utf-8", errors="replace"))
    modules = [s for s in stmts if s.keyword in ("module", "submodule")]
    if len(modules) != 1:
        raise YangSyntaxError(f"{path}: expected exactly one module, found {len(modules)}")
    return modules[0]
