"""Render CLI intent as a Jinja2 template.

Output conventions (work with Ansible's template defaults, trim_blocks=True):
- control tags ({% if %}, {% endif %}) start at column 0, so they leave no
  stray whitespace; command lines carry their own indentation
- one space of indentation per CLI submode, as IOS and IOS-XR print config
- consecutive branches of one NSO <?if?>/<?elif?>/<?else?> chain become one
  Jinja if/elif/else; anything else gets its own block
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from ..intent.expr import Guard
from ..intent.model import Glue, Line, Opt, Token, Value, Word
from .jinja_expr import JinjaExpr


@dataclass
class RenderedLine:
    text: str
    line: Optional[Line] = None  # intent line it came from (None for control tags)


@dataclass
class _Open:
    guard: Guard
    started_branch: int
    emitted: bool = True  # False: same condition as the enclosing block, no tag written
    cond: str = ""


class JinjaCliRenderer:
    INDENT = " "

    def __init__(self, jexpr: JinjaExpr):
        self.j = jexpr
        self.out: List[RenderedLine] = []

    # ------------------------------------------------------------- tokens
    def _tok(self, t: Token, ctx_guards: List[Guard]) -> str:
        if isinstance(t, Word):
            return t.text
        if isinstance(t, Value):
            return self.j.interp(t.interp)
        if isinstance(t, Glue):
            return "".join(self._tok(p, ctx_guards) for p in t.parts)
        if isinstance(t, Opt):
            inner = self._tokens(t.tokens, ctx_guards + t.guards)
            cond = " and ".join(self.j.guard(g) for g in t.guards)
            # '+%}' disables trim_blocks for this tag: an inline endif at the end of a
            # line must not swallow that line's newline.
            return "{% if " + cond + " +%} " + inner + "{% endif +%}"
        raise TypeError(t)

    def _tokens(self, toks: List[Token], ctx_guards: List[Guard]) -> str:
        out = ""
        for t in toks:
            s = self._tok(t, ctx_guards)
            if isinstance(t, Opt):
                out += s  # Opt renders its own leading space
            else:
                out += (" " if out else "") + s
        return out

    # ------------------------------------------------------------- guards
    def _close(self, stack: List[_Open], depth: int) -> None:
        while len(stack) > depth:
            if stack.pop().emitted:
                self.out.append(RenderedLine("{% endif %}"))

    def _sync(self, stack: List[_Open], base: int, want: List[Guard]) -> None:
        """Make the open guard blocks (beyond ``base``) equal ``want``."""
        keep = 0
        while (keep < len(want) and base + keep < len(stack)
               and stack[base + keep].guard.key() == want[keep].key()):
            keep += 1
        # Same if-chain, next branch, at the innermost differing level -> elif/else.
        if (keep < len(want) and base + keep == len(stack) - 1):
            cur = stack[-1]
            g = want[keep]
            if (cur.emitted and g.chain_id is not None and g.chain_id == cur.guard.chain_id
                    and g.branch == cur.guard.branch + 1 and cur.started_branch == 0
                    and g.origin in ("elif", "else")):
                self.out.append(RenderedLine(
                    "{% else %}" if g.expr is None
                    else "{% elif " + self.j.boolean(g.expr) + " %}"))
                stack[-1] = _Open(g, cur.started_branch, cond=self.j.guard(g))
                keep += 1
        self._close(stack, base + keep)
        for g in want[keep:]:
            cond = self.j.guard(g)
            enclosing = next((o.cond for o in reversed(stack) if o.emitted), None)
            if cond == enclosing:
                stack.append(_Open(g, g.branch, emitted=False, cond=cond))
                continue
            self.out.append(RenderedLine("{% if " + cond + " %}"))
            stack.append(_Open(g, g.branch, cond=cond))

    # -------------------------------------------------------------- lines
    def render(self, lines: List[Line], header: List[str]) -> List[RenderedLine]:
        self.out = [RenderedLine("{# " + h + " #}") for h in header]
        self._lines(lines, [], 0)
        return self.out

    def _lines(self, lines: List[Line], parent_guards: List[Guard], indent: int) -> None:
        stack: List[_Open] = []
        for ln in lines:
            rel = ln.guards[len(parent_guards):]
            self._sync(stack, 0, rel)
            if ln.kind == "group":
                self._lines(ln.children, ln.guards, indent)
                continue
            text = self._tokens(ln.tokens, ln.guards)
            if ln.negate:
                text = "no " + text
            self.out.append(RenderedLine(self.INDENT * indent + text, ln))
            if ln.kind == "mode":
                self._lines(ln.children, ln.guards, indent + 1)
                if ln.exit_cmd:
                    self.out.append(RenderedLine(self.INDENT * indent + ln.exit_cmd, ln))
        self._close(stack, 0)


def render_text(rendered: List[RenderedLine]) -> str:
    return "\n".join(r.text for r in rendered) + "\n"


def explanations(rendered: List[RenderedLine]) -> List[Tuple[int, str, List[str]]]:
    """(1-based line number, text, reasons) for each command line."""
    out = []
    for i, r in enumerate(rendered, 1):
        if r.line is not None:
            out.append((i, r.text.strip(), r.line.explain))
    return out
