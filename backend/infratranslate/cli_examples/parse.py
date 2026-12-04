"""Read indentation-style CLI (IOS, IOS-XE, IOS-XR, NX-OS, EOS) into a tree.

No device model is used: a line's children are the lines indented under it.
Separator and banner lines that carry no configuration are skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Tuple

# Commands whose argument is free text: the rest of the line is one value.
FREE_TEXT = frozenset({"description", "remark", "alias", "name"})

_SKIP = re.compile(r"^(!.*|end|Building configuration.*|Current configuration.*|"
                   r"Last configuration change.*)$")


@dataclass
class Node:
    text: str  # the line without indentation
    indent: str
    tokens: List[str]
    free_text: bool  # tokens == [keyword, rest of line]
    line_no: int
    children: List["Node"] = field(default_factory=list)


def tokenize(text: str) -> Tuple[List[str], bool]:
    parts = text.split()
    if len(parts) >= 2 and parts[0].lower() in FREE_TEXT:
        return [parts[0], text.split(None, 1)[1].strip()], True
    return parts, False


def parse(text: str) -> List[Node]:
    roots: List[Node] = []
    stack: List[Tuple[int, Node]] = []
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.replace("\t", "    ").rstrip()
        body = line.strip()
        if not body or _SKIP.match(body):
            continue
        width = len(line) - len(line.lstrip(" "))
        tokens, free = tokenize(body)
        node = Node(body, line[:width], tokens, free, no)
        while stack and stack[-1][0] >= width:
            stack.pop()
        (stack[-1][1].children if stack else roots).append(node)
        stack.append((width, node))
    return roots


def flatten(nodes: List[Node], depth: int = 0) -> List[Tuple[int, str]]:
    """(depth, normalised text) per line: what a round trip must reproduce."""
    out: List[Tuple[int, str]] = []
    for n in nodes:
        out.append((depth, " ".join(n.tokens)))
        out.extend(flatten(n.children, depth + 1))
    return out
