"""Build CLI intent from template instance nodes using NED YANG annotations.

Tail-f CLI NEDs encode how config prints as CLI in ``tailf:cli-*``
annotations. This module implements the rendering-relevant subset:

  drop-node-name, no-keyword, add-mode, suppress-mode, compact-syntax,
  sequence-commands, break-sequence-commands, prefix-key, allow-join-with-key,
  expose-key-name, hide-in-submode, flat-list-syntax, boolean-no,
  no-value-on-delete, exit-command, alt-name

Annotations that only affect NSO's diffing/ordering (delete-when-empty,
reset-*, diff-dependency, ...) do not change rendered config and are ignored.

Children render in NED schema order, as NSO itself sends them, not in the
order they appear in the template.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from ..intent.expr import Guard, Interp
from ..intent.model import Glue, Line, Opt, Token, Value, Word
from ..nso.template import InstanceNode
from ..yang.schema import SchemaNode

FALLBACK_CONFIDENCE = 0.5
UNMODELED_CONFIDENCE = 0.85

# Annotations this builder renders.
RENDERED = {
    "drop-node-name", "no-keyword", "add-mode", "suppress-mode", "compact-syntax",
    "sequence-commands", "break-sequence-commands", "prefix-key", "before-key",
    "allow-join-with-key", "expose-key-name", "hide-in-submode", "flat-list-syntax",
    "boolean-no", "no-value-on-delete", "exit-command", "multi-value", "preformatted",
}
# Annotations that only affect how NSO parses device output or prompts.
PARSE_ONLY = {
    "incomplete-command", "optional-in-sequence", "full-command", "disallow-value",
    "no-key-completion", "suppress-key-abbreviation", "show-no", "mode-name",
    "allow-range", "suppress-range", "range-list-syntax", "incomplete-no", "allow-wildcard",
}
# Annotations that only affect NSO's diff/ordering of changes to the device.
DIFF_ONLY = {
    "delete-when-empty", "reset-siblings", "reset-container", "diff-dependency",
    "suppress-leafref-in-diff", "remove-before-change", "diff-delete-before", "diff-before",
    "diff-after", "explicit-exit", "trim-default", "show-with-default", "show-long-obu-diffs",
    "diff-delete-after", "diff-set-after", "replace-all", "recursive-delete",
}
KNOWN = RENDERED | PARSE_ONLY | DIFF_ONLY


class BuildIssue:
    def __init__(self, kind: str, message: str, line: int, path: str = ""):
        self.kind, self.message, self.line, self.path = kind, message, line, path


def _rel(child: List[Guard], parent: List[Guard]) -> List[Guard]:
    return child[len(parent):]


def _is_true_literal(interp: Optional[Interp]) -> Optional[bool]:
    if interp is not None and interp.is_literal:
        v = interp.literal().strip().lower()
        if v in ("true", "false"):
            return v == "true"
    return None


class CliBuilder:
    def __init__(self, module: SchemaNode):
        self.module = module
        self.issues: List[BuildIssue] = []
        self.unmodeled: Dict[str, int] = {}  # annotation -> times seen on rendered nodes

    # ------------------------------------------------------------------ api
    def build(self, roots: List[InstanceNode]) -> List[Line]:
        return self._children(self.module, roots, [], [])

    # -------------------------------------------------------------- helpers
    def _order(self, schema: SchemaNode, insts: List[InstanceNode]):
        """Pair instance nodes with schema children, in schema order.

        Returns (pairs, unknown): pairs is [(schema_child, inst)], unknown are
        instance nodes with no matching schema node.
        """
        by_tag: Dict[str, List[InstanceNode]] = {}
        for i in insts:
            by_tag.setdefault(i.tag, []).append(i)
        pairs = []
        for name, sch in schema.children.items():
            for inst in by_tag.pop(name, []):
                pairs.append((sch, inst))
        unknown = [i for lst in by_tag.values() for i in lst]
        return pairs, unknown

    def _name_tokens(self, sch: SchemaNode, why: List[str]) -> List[Token]:
        if sch.cli("drop-node-name") or sch.cli("no-keyword"):
            which = "drop-node-name" if sch.cli("drop-node-name") else "no-keyword"
            why.append(f"{sch.name}: cli-{which}, keyword not printed")
            return []
        if sch.cli_name != sch.name:
            why.append(f"{sch.name}: printed as '{sch.cli_name}' (tailf:alt-name)")
        return [Word(sch.cli_name)]

    # ---------------------------------------------------------- dispatcher
    def _children(self, schema: SchemaNode, insts: List[InstanceNode], prefix: List[Token],
                  parent_guards: List[Guard]) -> List[Line]:
        pairs, unknown = self._order(schema, insts)
        lines: List[Line] = []
        for sch, inst in pairs:
            lines.extend(self._node(sch, inst, prefix, parent_guards))
        for inst in unknown:
            lines.extend(self._fallback(schema, inst, prefix))
        return lines

    def _unmodeled(self, sch: SchemaNode) -> List[str]:
        return sorted(k[4:] for k in sch.ext if k.startswith("cli-") and k[4:] not in KNOWN)

    def _mark(self, lines: List[Line], sch: SchemaNode) -> List[Line]:
        um = self._unmodeled(sch)
        if um:
            for ln in lines:
                ln.confidence = min(ln.confidence, UNMODELED_CONFIDENCE)
                ln.explain.append(f"{sch.name}: annotation(s) not modeled yet: "
                                  + ", ".join("cli-" + u for u in um))
            for u in um:
                self.unmodeled[u] = self.unmodeled.get(u, 0) + 1
        return lines

    def _node(self, sch: SchemaNode, inst: InstanceNode, prefix: List[Token],
              parent_guards: List[Guard]) -> List[Line]:
        return self._mark(self._node_inner(sch, inst, prefix, parent_guards), sch)

    def _node_inner(self, sch: SchemaNode, inst: InstanceNode, prefix: List[Token],
                    parent_guards: List[Guard]) -> List[Line]:
        if sch.kind == "leaf":
            return [self._leaf(sch, inst, prefix)]
        if sch.kind == "leaf-list":
            return [self._leaf(sch, inst, prefix, is_list=True)]
        if sch.kind == "container":
            return self._container(sch, inst, prefix)
        if sch.kind == "list":
            return self._list(sch, inst, prefix)
        return self._fallback(sch.parent or sch, inst, prefix)

    # --------------------------------------------------------------- leaves
    def _leaf_tokens(self, sch: SchemaNode, inst: InstanceNode, why: List[str],
                     deleting: bool = False):
        """Tokens for a leaf, and whether the command is negated."""
        tokens = self._name_tokens(sch, why)
        btype = sch.base_type()
        negate = False
        if btype == "empty":
            why.append(f"{sch.name}: type empty, keyword only")
        elif btype == "boolean" and sch.cli("boolean-no"):
            lit = _is_true_literal(inst.value)
            if lit is False:
                negate = True
                why.append(f"{sch.name}: cli-boolean-no, false prints as 'no {sch.cli_name}'")
            elif lit is None and inst.value is not None:
                self.issues.append(BuildIssue(
                    "dynamic-boolean", f"{sch.path}: boolean with cli-boolean-no set from an "
                    "expression; rendered as the true form only", inst.line, sch.path))
        elif inst.value is not None:
            if deleting and sch.cli("no-value-on-delete"):
                why.append(f"{sch.name}: cli-no-value-on-delete, value omitted in the no form")
            else:
                tokens.append(Value(inst.value, sch))
        return tokens, negate

    def _leaf(self, sch: SchemaNode, inst: InstanceNode, prefix: List[Token],
              is_list: bool = False) -> Line:
        why: List[str] = [f"{sch.path}: {sch.kind}"]
        deleting = inst.tags == "delete"
        tokens, negate = self._leaf_tokens(sch, inst, why, deleting)
        if deleting:
            negate = True
            why.append(f'{sch.name}: tags="delete" inside a create template prints the '
                       "'no' form (NSO removes the line)")
        if is_list and sch.cli("flat-list-syntax"):
            why.append(f"{sch.name}: cli-flat-list-syntax")
        return Line(prefix + tokens, list(inst.guards), negate=negate, explain=why,
                    schema_path=sch.path, source_line=inst.line,
                    replace=inst.tags == "replace")

    # ------------------------------------------------------------ inline
    def _inline(self, sch: SchemaNode, insts: List[InstanceNode], parent_guards: List[Guard],
                why: List[str]) -> List[Token]:
        """Children of a compact/sequence container rendered on one line."""
        pairs, unknown = self._order(sch, insts)
        out: List[Token] = []
        for csch, inst in pairs:
            um = self._unmodeled(csch)
            if um:
                why.append(f"{csch.name}: annotation(s) not modeled yet: "
                           + ", ".join("cli-" + u for u in um))
                for u in um:
                    self.unmodeled[u] = self.unmodeled.get(u, 0) + 1
            if csch.kind in ("leaf", "leaf-list"):
                toks, negate = self._leaf_tokens(csch, inst, why)
                if negate:
                    toks = [Word("no")] + toks
            elif csch.kind == "container":
                toks = self._name_tokens(csch, why) + self._inline(csch, inst.children,
                                                                   inst.guards, why)
            else:  # a list inside a one-line command: render key values inline
                toks = self._name_tokens(csch, why) + self._key_tokens(csch, inst, why)
            rel = _rel(inst.guards, parent_guards)
            out.extend([Opt(rel, toks)] if rel else toks)
        for inst in unknown:
            self.issues.append(BuildIssue("not-in-ned", f"<{inst.tag}> is not in the NED schema "
                                          f"under {sch.path}", inst.line, sch.path))
            out.append(Word(inst.tag))
            if inst.value is not None:
                out.append(Value(inst.value))
        return out

    # ---------------------------------------------------------- containers
    def _container(self, sch: SchemaNode, inst: InstanceNode, prefix: List[Token]) -> List[Line]:
        why: List[str] = [f"{sch.path}: container"]
        mine = prefix + self._name_tokens(sch, why)
        replace = inst.tags == "replace"
        if inst.tags == "delete":
            why.append('tags="delete": prints the no form of the whole container')
            return [Line(mine, list(inst.guards), negate=True, explain=why,
                         schema_path=sch.path, source_line=inst.line)]
        if sch.cli("add-mode"):
            why.append(f"{sch.name}: cli-add-mode, opens a submode")
            kids = self._children(sch, inst.children, [], inst.guards)
            return [Line(mine, list(inst.guards), kind="mode", children=kids, explain=why,
                         exit_cmd=self._exit(sch), schema_path=sch.path,
                         source_line=inst.line, replace=replace)]
        if sch.cli("compact-syntax") or sch.cli("sequence-commands"):
            which = [a for a in ("compact-syntax", "sequence-commands") if sch.cli(a)]
            why.append(f"{sch.name}: cli-{' + cli-'.join(which)}, children on one line")
            on_line, after = self._split_sequence(sch, inst.children)
            line = Line(mine + self._inline(sch, on_line, inst.guards, why), list(inst.guards),
                        explain=why, schema_path=sch.path, source_line=inst.line,
                        replace=replace)
            if not after:
                return [line]
            why.append("cli-break-sequence-commands: later children are separate commands")
            return [line] + self._children(sch, after, mine, inst.guards)
        if not inst.children:
            why.append(f"{sch.name}: presence/empty container, keyword only")
            return [Line(mine, list(inst.guards), explain=why, schema_path=sch.path,
                         source_line=inst.line, replace=replace)]
        why.append(f"{sch.name}: plain container, keyword prefixes each child command")
        kids = self._children(sch, inst.children, mine, inst.guards)
        return [Line([], list(inst.guards), kind="group", children=kids, explain=why,
                     schema_path=sch.path, source_line=inst.line, replace=replace)]

    # --------------------------------------------------------------- lists
    def _key_tokens(self, sch: SchemaNode, inst: InstanceNode, why: List[str]) -> List[Token]:
        toks: List[Token] = []
        for k in sch.keys:
            kinst = inst.child(k)
            if kinst is None or kinst.value is None:
                self.issues.append(BuildIssue("missing-key", f"{sch.path}: key '{k}' not set in "
                                              "template", inst.line, sch.path))
                continue
            if sch.cli("expose-key-name"):
                why.append(f"{sch.name}: cli-expose-key-name, prints '{k}' before its value")
                toks.append(Word(k))
            toks.append(Value(kinst.value, sch.child(k)))
        return toks

    def _split_sequence(self, sch: SchemaNode, insts: List[InstanceNode]):
        """Split children at the first schema child with cli-break-sequence-commands.

        Children before the break belong on the command line itself (sequence);
        the rest are separate commands (or submode content).
        """
        order = list(sch.children)
        brk = next((i for i, n in enumerate(order)
                    if sch.children[n].cli("break-sequence-commands")), len(order))
        idx = {n: i for i, n in enumerate(order)}
        before = [c for c in insts if idx.get(c.tag, len(order)) < brk]
        after = [c for c in insts if idx.get(c.tag, len(order)) >= brk]
        return before, after

    def _list(self, sch: SchemaNode, inst: InstanceNode, prefix: List[Token]) -> List[Line]:
        why: List[str] = [f"{sch.path}: list key={sch.keys}"]
        name = self._name_tokens(sch, why)
        rest = [c for c in inst.children if c.tag not in sch.keys]

        # cli-prefix-key: these leaves print before the key (or before key N).
        def is_prefix_key(c: InstanceNode) -> bool:
            n = sch.child(c.tag)
            return n is not None and n.cli("prefix-key") is not None
        pk = [c for c in rest if is_prefix_key(c)]
        rest = [c for c in rest if not is_prefix_key(c)]
        key_tokens = self._key_tokens(sch, inst, why)
        if pk:
            why.append("cli-prefix-key: " + ", ".join(c.tag for c in pk) + " printed before the key")
            key_tokens = self._inline(sch, pk, inst.guards, why) + key_tokens

        if (sch.cli("allow-join-with-key") and name and key_tokens and not pk
                and not sch.cli("expose-key-name")):
            why.append(f"{sch.name}: cli-allow-join-with-key, name and key joined "
                       f"(e.g. {sch.cli_name}0/0/0/1)")
            entry = prefix + [Glue([name[0], key_tokens[0]])] + key_tokens[1:]
        else:
            entry = prefix + name + key_tokens

        hidden = [c for c in rest if (sch.child(c.tag) is not None
                                      and sch.child(c.tag).cli("hide-in-submode"))]
        if hidden:
            why.append("cli-hide-in-submode children printed on the entry line")
            entry = entry + self._inline(sch, hidden, inst.guards, why)
            rest = [c for c in rest if c not in hidden]

        replace = inst.tags == "replace"
        if inst.tags == "delete":
            why.append('tags="delete": prints the no form of the list entry')
            return [Line(entry, list(inst.guards), negate=True, explain=why,
                         schema_path=sch.path, source_line=inst.line)]

        sequence = sch.cli("compact-syntax") or sch.cli("sequence-commands")
        if sequence:
            on_line, rest = self._split_sequence(sch, rest)
            if on_line:
                why.append(f"{sch.name}: sequence/compact syntax, "
                           + ", ".join(c.tag for c in on_line) + " on the entry line")
                entry = entry + self._inline(sch, on_line, inst.guards, why)

        if sch.cli("suppress-mode"):
            why.append(f"{sch.name}: cli-suppress-mode, no submode")
            if not rest:
                return [Line(entry, list(inst.guards), explain=why, schema_path=sch.path,
                             source_line=inst.line, replace=replace)]
            kids = self._children(sch, rest, entry, inst.guards)
            return [Line([], list(inst.guards), kind="group", children=kids, explain=why,
                         schema_path=sch.path, source_line=inst.line, replace=replace)]
        why.append(f"{sch.name}: list entry opens a submode")
        kids = self._children(sch, rest, [], inst.guards)
        return [Line(entry, list(inst.guards), kind="mode", children=kids, explain=why,
                     exit_cmd=self._exit(sch), schema_path=sch.path, source_line=inst.line,
                     replace=replace)]

    def _exit(self, sch: SchemaNode) -> Optional[str]:
        ec = sch.cli("exit-command")
        return ec if isinstance(ec, str) else None

    # ------------------------------------------------------------ fallback
    def _fallback(self, parent: SchemaNode, inst: InstanceNode, prefix: List[Token]) -> List[Line]:
        self.issues.append(BuildIssue(
            "not-in-ned", f"<{inst.tag}> is not in the NED schema under {parent.path}; rendered "
            "with the generic rule (verify against the device)", inst.line, parent.path))
        why = [f"{parent.path}/{inst.tag}: not in NED schema, generic rendering"]
        toks = prefix + [Word(inst.tag)] + ([Value(inst.value)] if inst.value else [])
        if not inst.children:
            return [Line(toks, list(inst.guards), explain=why, confidence=FALLBACK_CONFIDENCE,
                         source_line=inst.line, negate=inst.tags == "delete")]
        kids = []
        for c in inst.children:
            kids.extend(self._fallback(parent, c, toks))
        return [Line([], list(inst.guards), kind="group", children=kids, explain=why,
                     confidence=FALLBACK_CONFIDENCE, source_line=inst.line)]
