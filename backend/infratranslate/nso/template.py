"""Parse an NSO config template into an instance tree with guards.

The result keeps the NED-structured XML as data (element names, namespaces,
values as expression IR) plus every condition that applies to each element.
Nothing here knows about CLI: rendering happens later, from the intent model.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path as FsPath
from typing import Dict, List, Optional

from lxml import etree

from ..intent.expr import Guard, Interp, Path, Unsupported
from .xpath import parse_interp, parse_xpath

CONFIG_NS = "http://tail-f.com/ns/config/1.0"
NCS_NS = "http://tail-f.com/ns/ncs"

# Processing instructions we understand; the rest are reported.
FLOW_PIS = {"if", "elif", "else", "end"}
BLOCK_PIS = {"foreach", "for", "with-context", "in-context"}  # open a block closed by <?end?>
INLINE_PIS = {"set", "copy-tree", "save-context", "switch-context", "set-root-node",
              "set-context-node", "macro", "expand"}

_chain_ids = itertools.count(1)


@dataclass
class TemplateIssue:
    kind: str  # unsupported-pi | xpath | structure
    message: str
    line: int
    source: str = ""


@dataclass
class InstanceNode:
    tag: str
    ns: str
    line: int
    value: Optional[Interp] = None
    tags: Optional[str] = None  # NSO tags= attribute: merge|replace|delete|create|nocreate
    guards: List[Guard] = field(default_factory=list)  # cumulative, outermost first
    children: List["InstanceNode"] = field(default_factory=list)

    def child(self, tag: str) -> Optional["InstanceNode"]:
        for c in self.children:
            if c.tag == tag:
                return c
        return None


@dataclass
class DeviceBlock:
    name: Optional[Interp]
    guards: List[Guard]
    # NED namespace -> top-level config elements in that namespace
    roots: Dict[str, List[InstanceNode]]
    line: int


@dataclass
class ParsedTemplate:
    name: str
    path: str
    devices: List[DeviceBlock]
    issues: List[TemplateIssue]


def _split(tag: str):
    if tag.startswith("{"):
        ns, local = tag[1:].split("}", 1)
        return ns, local
    return "", tag


def _pi_expr(pi_text: str) -> str:
    t = (pi_text or "").strip()
    if t.startswith("{") and t.endswith("}"):
        return t[1:-1]
    return t


class _Frame:
    def __init__(self, chain_id: int, guard: Guard):
        self.chain_id = chain_id
        self.current = guard
        self.priors = [guard.expr] if guard.expr is not None else []


def _children_with_guards(el, issues: List[TemplateIssue]):
    """Yield (child_element, local_guards) applying <?if?>-style PIs among siblings."""
    stack: List[_Frame] = []
    for ch in el:
        if isinstance(ch, etree._Comment):
            continue
        if isinstance(ch, etree._ProcessingInstruction):
            target, text = ch.target, ch.text or ""
            line = ch.sourceline or 0
            if target == "if":
                cid = next(_chain_ids)
                g = Guard(parse_xpath(_pi_expr(text)), text.strip(), "if", cid, 0)
                stack.append(_Frame(cid, g))
            elif target in ("elif", "else"):
                if not stack:
                    issues.append(TemplateIssue("structure", f"<?{target}?> without <?if?>", line))
                    continue
                f = stack[-1]
                expr = parse_xpath(_pi_expr(text)) if target == "elif" else None
                g = Guard(expr, text.strip() if target == "elif" else "else", target, f.chain_id,
                          f.current.branch + 1, list(f.priors))
                if expr is not None:
                    f.priors.append(expr)
                f.current = g
            elif target == "end":
                if not stack:
                    issues.append(TemplateIssue("structure", "<?end?> without opening PI", line))
                    continue
                stack.pop()
            elif target in BLOCK_PIS:
                issues.append(TemplateIssue(
                    "unsupported-pi", f"<?{target} {text.strip()}?> is not translated yet; "
                    "the enclosed elements are rendered once, without the loop/context change",
                    line, text.strip()))
                cid = next(_chain_ids)
                stack.append(_Frame(cid, Guard(Unsupported(f"<?{target} {text.strip()}?>",
                                                           f"<?{target}?> not translated"),
                                               f"{target} {text.strip()}", "if", cid, 0)))
            elif target in INLINE_PIS:
                issues.append(TemplateIssue("unsupported-pi",
                                            f"<?{target} {text.strip()}?> is not translated yet",
                                            line, text.strip()))
            else:
                issues.append(TemplateIssue("unsupported-pi", f"unknown PI <?{target}?>", line))
            continue
        yield ch, [f.current for f in stack]
    if stack:
        issues.append(TemplateIssue("structure", f"{len(stack)} unclosed <?if?>/<?end?> block(s)",
                                    el.sourceline or 0))


def _build(el, inherited: List[Guard], issues: List[TemplateIssue]) -> InstanceNode:
    ns, local = _split(el.tag)
    guards = list(inherited)
    when = el.get("when")
    if when:
        expr_src = _pi_expr(when)
        guards.append(Guard(parse_xpath(expr_src), expr_src, "when", next(_chain_ids), 0))
    node = InstanceNode(local, ns, el.sourceline or 0, tags=el.get("tags"))
    has_elem_children = any(isinstance(c.tag, str) for c in el)
    text = (el.text or "").strip()
    if not has_elem_children and text:
        node.value = parse_interp(text)
        # NSO skips a node whose value is a path that selects nothing.
        if node.value.is_single_expr and isinstance(node.value.parts[0], Path):
            p = node.value.parts[0]
            guards.append(Guard(p, "{" + text.strip("{}") + "}", "value-exists",
                                next(_chain_ids), 0))
    node.guards = guards
    for ch, local_guards in _children_with_guards(el, issues):
        node.children.append(_build(ch, guards + local_guards, issues))
    return node


def parse_template(path: FsPath) -> ParsedTemplate:
    parser = etree.XMLParser(remove_comments=True, remove_blank_text=True)
    tree = etree.parse(str(path), parser)
    root = tree.getroot()
    issues: List[TemplateIssue] = []
    devices: List[DeviceBlock] = []

    def visit(el, guards: List[Guard]):
        ns, local = _split(el.tag)
        if ns == NCS_NS and local == "device":
            name_el = el.find(f"{{{NCS_NS}}}name")
            name = parse_interp((name_el.text or "").strip()) if name_el is not None else None
            cfg = el.find(f"{{{NCS_NS}}}config")
            roots: Dict[str, List[InstanceNode]] = {}
            if cfg is not None:
                for ch, local_guards in _children_with_guards(cfg, issues):
                    node = _build(ch, guards + local_guards, issues)
                    roots.setdefault(node.ns, []).append(node)
            devices.append(DeviceBlock(name, guards, roots, el.sourceline or 0))
            return
        for ch, local_guards in _children_with_guards(el, issues):
            visit(ch, guards + local_guards)

    visit(root, [])
    if not devices:
        issues.append(TemplateIssue("structure", "no /devices/device block found", 1))
    return ParsedTemplate(FsPath(path).stem, str(path), devices, issues)
