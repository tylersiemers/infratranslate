"""Infer a Jinja2 template and its variables from examples of one service's CLI.

1. Parse each example into an indentation tree.
2. Align lines across examples, block by block: lines pair up by command
   keyword and shape; a line found in only some examples becomes optional.
3. Within an aligned line, tokens equal in every example stay literal; the
   rest become slots. A token that differs only in part (GigabitEthernet0/0/1
   vs GigabitEthernet0/0/2) gets a slot for just that part. Free-text
   commands (description ...) are one slot.
4. Slots holding the same value in every example become one variable (the
   VLAN in `interface X.100` and `encapsulation dot1q 100`).
5. Variables are named from the keywords around them and typed from values.
6. The template is rendered with each example's values and must reproduce
   that example exactly; anything else is reported, never hidden.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field
from difflib import unified_diff
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import jinja2
from jinja2.sandbox import SandboxedEnvironment

from .parse import Node, flatten, parse

MIN_SIM = 0.4    # weakest pairing of two lines as "the same line"
WEAK_SIM = 0.6   # below this, a pairing is reported for review
MAX_EXAMPLES = 20

# ------------------------------------------------------------ value typing
ATOMIC = {"integer", "netmask", "ipv4", "ipv6", "ipv4_prefix", "ipv6_prefix", "mac",
          "route_distinguisher"}
_MASK_OCTETS = {"255", "254", "252", "248", "240", "224", "192", "128", "0"}


def classify(v: str) -> str:
    if re.fullmatch(r"\d+", v):
        return "integer" if v == "0" or not v.startswith("0") else "string"
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.version == 4:
            octets = v.split(".")
            bits = "".join(f"{int(o):08b}" for o in octets)
            if octets[0] in ("255", "254", "252", "248", "240", "224", "192", "128") \
                    and set(octets) <= _MASK_OCTETS and re.fullmatch(r"1+0*", bits):
                return "netmask"
            return "ipv4"
        return "ipv6"
    if "/" in v:
        try:
            net = ipaddress.ip_network(v, strict=False)
            return f"ipv{net.version}_prefix"
        except ValueError:
            pass
    if re.fullmatch(r"[0-9a-fA-F]{4}(\.[0-9a-fA-F]{4}){2}|([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}", v):
        return "mac"
    if re.fullmatch(r"\d+:\d+|\d{1,3}(\.\d{1,3}){3}:\d+", v):
        return "route_distinguisher"
    if re.fullmatch(r"[A-Za-z][A-Za-z-]*\d+(/\d+)*(\.\d+)?", v):
        return "interface"
    return "string"


def type_of(values: Iterable[str]) -> str:
    kinds = {classify(v) for v in values if v}
    if not kinds:
        return "string"
    return kinds.pop() if len(kinds) == 1 else "string"


def shape(tok: str) -> str:
    """A token with its values blurred, for matching lines across examples.

    Numbers, addresses and names (anything with a capital letter) blur;
    lowercase keywords stay as they are.
    """
    t = classify(tok)
    if t in ATOMIC:
        return f"<{t}>"
    if re.search(r"[A-Z]", tok):
        return "<name>"
    return re.sub(r"\d+", "#", tok)


# --------------------------------------------------------- sequence helpers
def lcs_pairs(a: Sequence, b: Sequence) -> List[Tuple[int, int]]:
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            dp[i][j] = dp[i + 1][j + 1] + 1 if a[i] == b[j] else max(dp[i + 1][j], dp[i][j + 1])
    out, i, j = [], 0, 0
    while i < n and j < m:
        if a[i] == b[j]:
            out.append((i, j))
            i, j = i + 1, j + 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def skeleton(seqs: List[Sequence]) -> List:
    """The items common to every sequence, in order."""
    skel = list(seqs[0])
    for s in seqs[1:]:
        skel = [skel[i] for i, _ in lcs_pairs(skel, s)]
    return skel


def similarity(a: Node, b: Node) -> float:
    """How alike two lines are: same keyword required; shapes, exact tokens and
    the lines under them count. Identical lines score highest."""
    if a.tokens[0] != b.tokens[0]:
        return 0.0
    ta, tb = (a.tokens[:1], b.tokens[:1]) if a.free_text and b.free_text else (a.tokens, b.tokens)
    longest = max(len(ta), len(tb))
    shapes = len(lcs_pairs([shape(t) for t in ta], [shape(t) for t in tb])) / longest
    exact = len(lcs_pairs(ta, tb)) / longest
    score = 0.5 * shapes + 0.5 * exact
    if a.children and b.children:
        ca, cb = [c.tokens[0] for c in a.children], [c.tokens[0] for c in b.children]
        score += 0.2 * len(lcs_pairs(ca, cb)) / max(len(ca), len(cb))
    return score + (0.25 if a.text == b.text else 0.0)


# --------------------------------------------------------------- the model
@dataclass
class Piece:
    id: str = ""
    text: str = ""                                 # literal text
    values: Optional[List[Optional[str]]] = None   # a slot: value per example
    var: Optional["Var"] = None
    ctx: Dict[str, Optional[str]] = field(default_factory=dict)

    @property
    def is_slot(self) -> bool:
        return self.values is not None


@dataclass
class Word:
    pieces: List[Piece]
    optional: bool = False  # one slot that is empty in some examples


@dataclass
class ALine:
    """One line of the template: the matching line in each example, if any."""
    nodes: List[Optional[Node]]
    children: List["ALine"] = field(default_factory=list)
    id: str = ""
    words: List[Word] = field(default_factory=list)
    cond_var: Optional["Var"] = None   # set for a line only some examples have
    cond_defined: bool = False         # test "var is defined", not a boolean flag

    @property
    def cond(self) -> Optional[str]:
        if self.cond_var is None:
            return None
        return f"{self.cond_var.name} is defined" if self.cond_defined else self.cond_var.name

    def first(self) -> Node:
        return next(n for n in self.nodes if n is not None)

    def present(self) -> Set[int]:
        return {e for e, n in enumerate(self.nodes) if n is not None}


@dataclass
class Var:
    name: str
    values: List[Optional[object]]   # per example; None: not set for it
    slots: List[Piece] = field(default_factory=list)
    kind: str = "value"              # value | flag
    type: str = "string"
    auto_name: str = ""
    locked: bool = False             # unlinked by the user: never merged
    line_ids: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"name": self.name, "auto_name": self.auto_name, "kind": self.kind,
                "type": self.type, "values": self.values,
                "required": all(v is not None for v in self.values),
                "places": [s.id for s in self.slots], "lines": self.line_ids}


@dataclass
class Overrides:
    make_variable: List[str] = field(default_factory=list)  # literal piece ids
    unlink: List[str] = field(default_factory=list)         # slot ids kept separate
    rename: Dict[str, str] = field(default_factory=dict)    # current name -> new


@dataclass
class Result:
    name: str
    labels: List[str]
    template: str
    variables: List[Var]
    inputs: List[dict]
    roundtrip: List[dict]
    findings: List[dict]
    rows: List[dict]

    @property
    def confidence(self) -> float:
        return sum(r["ok"] for r in self.roundtrip) / len(self.roundtrip)

    def schema(self) -> dict:
        return {"template": self.name, "examples": self.labels, "variables": {
            v.name: {"type": v.type, "required": all(x is not None for x in v.values),
                     "used_on_lines": v.line_ids,
                     "examples": [x for x in v.values if x is not None]}
            for v in self.variables}}

    def to_doc(self) -> dict:
        return {"name": self.name, "labels": self.labels, "template": self.template,
                "variables": [v.to_dict() for v in self.variables], "inputs": self.inputs,
                "roundtrip": self.roundtrip, "confidence": self.confidence,
                "findings": self.findings, "rows": self.rows, "schema": self.schema()}


class InferError(ValueError):
    pass


# --------------------------------------------------------------- alignment
class _Aligner:
    def __init__(self, n: int):
        self.n = n
        self.weak: List[Tuple[str, str]] = []

    def align(self, lists: List[Optional[List[Node]]]) -> List[ALine]:
        cols: List[ALine] = []
        for e, lst in enumerate(lists):
            if lst is None:
                continue
            if not cols:
                cols = [ALine([None] * self.n) for _ in lst]
                for c, node in zip(cols, lst):
                    c.nodes[e] = node
                continue
            cols = self._merge(cols, lst, e)
        for c in cols:
            c.children = self.align([nd.children if nd else None for nd in c.nodes])
        return cols

    def _merge(self, cols: List[ALine], lst: List[Node], e: int) -> List[ALine]:
        m, k = len(cols), len(lst)
        sim = [[max(similarity(nd, node) for nd in c.nodes if nd) for node in lst] for c in cols]
        dp = [[0.0] * (k + 1) for _ in range(m + 1)]
        for i in range(1, m + 1):
            for j in range(1, k + 1):
                best = max(dp[i - 1][j], dp[i][j - 1])
                s = sim[i - 1][j - 1]
                if s >= MIN_SIM:
                    best = max(best, dp[i - 1][j - 1] + s)
                dp[i][j] = best
        ops: List[Tuple[str, int, int]] = []
        i, j = m, k
        # Walk back from the end taking gaps before matches on ties, so extra
        # lines become optional at the end and earlier lines pair up first.
        while i > 0 or j > 0:
            s = sim[i - 1][j - 1] if i > 0 and j > 0 else 0.0
            if i > 0 and dp[i][j] == dp[i - 1][j]:
                ops.append(("col", i - 1, -1))
                i -= 1
            elif j > 0 and dp[i][j] == dp[i][j - 1]:
                ops.append(("node", -1, j - 1))
                j -= 1
            elif i > 0 and j > 0 and s >= MIN_SIM:
                ops.append(("match", i - 1, j - 1))
                i, j = i - 1, j - 1
            elif i > 0:
                ops.append(("col", i - 1, -1))
                i -= 1
            else:
                ops.append(("node", -1, j - 1))
                j -= 1
        out: List[ALine] = []
        for op, ci, nj in reversed(ops):
            if op == "match":
                cols[ci].nodes[e] = lst[nj]
                if sim[ci][nj] < WEAK_SIM:
                    self.weak.append((cols[ci].first().text, lst[nj].text))
                out.append(cols[ci])
            elif op == "col":
                out.append(cols[ci])
            else:
                c = ALine([None] * self.n)
                c.nodes[e] = lst[nj]
                out.append(c)
        return out


# ------------------------------------------------------------ slot finding
_PIECE = re.compile(r"[A-Za-z_-]+|[\d/:]+|.")


def _build_words(al: ALine, n: int) -> None:
    present = [(e, nd) for e, nd in enumerate(al.nodes) if nd is not None]
    seqs = [nd.tokens for _, nd in present]
    skel = skeleton(seqs)
    pos = [[j for _, j in lcs_pairs(skel, s)] for s in seqs]
    free = all(nd.free_text for _, nd in present)
    words: List[Word] = []
    for g in range(len(skel) + 1):
        runs, starts = [], []
        for k, s in enumerate(seqs):
            start = pos[k][g - 1] + 1 if g > 0 else 0
            end = pos[k][g] if g < len(skel) else len(s)
            runs.append(s[start:end])
            starts.append(start)
        if any(runs):
            atomic = free and all(st <= 1 for st in starts)
            words.append(_slot_word(runs, [e for e, _ in present], n, atomic,
                                    split_short=seqs[0][0] == "interface"))
        if g < len(skel):
            words.append(Word([Piece(text=skel[g])]))
    al.words = words


def _full(values: Dict[int, str], n: int) -> List[Optional[str]]:
    return [values.get(e) for e in range(n)]


def _slot_word(runs: List[List[str]], present: List[int], n: int, atomic: bool,
               split_short: bool = False) -> Word:
    """A slot for differing tokens; split a token when only part of it differs
    (Bundle-Ether10 vs Bundle-Ether20), but keep short names (r1, r2) whole."""
    single = all(len(r) == 1 for r in runs)
    if single and not atomic and not any(classify(r[0]) in ATOMIC for r in runs):
        pieces = [_PIECE.findall(r[0]) for r in runs]
        pskel = skeleton(pieces)
        letters = sum(len(p) for p in pskel if re.fullmatch(r"[A-Za-z_-]+", p))
        if letters >= 3 or (letters and split_short):
            ppos = [[j for _, j in lcs_pairs(pskel, s)] for s in pieces]
            out: List[Piece] = []
            for g in range(len(pskel) + 1):
                vals = {}
                for k, s in enumerate(pieces):
                    start = ppos[k][g - 1] + 1 if g > 0 else 0
                    end = ppos[k][g] if g < len(pskel) else len(s)
                    vals[present[k]] = "".join(s[start:end])
                if any(vals.values()):
                    out.append(Piece(values=_full(vals, n)))
                if g < len(pskel):
                    out.append(Piece(text=pskel[g]))
            return Word(out)
    vals = {present[k]: " ".join(r) for k, r in enumerate(runs)}
    return Word([Piece(values=_full(vals, n))], optional=any(v == "" for v in vals.values()))


def _walk(lines: List[ALine]) -> Iterable[ALine]:
    for al in lines:
        yield al
        yield from _walk(al.children)


def _assign_ids(lines: List[ALine], prefix: str = "") -> None:
    for i, al in enumerate(lines, 1):
        al.id = f"{prefix}{i}"
        for wi, w in enumerate(al.words):
            for pi, p in enumerate(w.pieces):
                p.id = f"{al.id}:{wi}.{pi}"
        _assign_ids(al.children, al.id + ".")


def _set_context(lines: List[ALine], parent_kw: Optional[str] = None) -> None:
    for al in lines:
        kw = al.words[0].pieces[0].text if al.words and not al.words[0].pieces[0].is_slot else None
        free = all(nd.free_text for nd in al.nodes if nd)
        for wi, w in enumerate(al.words):
            prev, dist = None, 0
            for back in range(wi - 1, -1, -1):
                if all(not p.is_slot for p in al.words[back].pieces):
                    prev, dist = "".join(p.text for p in al.words[back].pieces), wi - back
                    break
            for pi, p in enumerate(w.pieces):
                if not p.is_slot:
                    continue
                role = None
                if len(w.pieces) > 1:
                    before = w.pieces[pi - 1].text if pi > 0 and not w.pieces[pi - 1].is_slot else ""
                    prefix = next((q.text for q in w.pieces[:pi] if not q.is_slot
                                   and re.fullmatch(r"[A-Za-z_-]+", q.text)), "")
                    role = "unit" if before == "." else "id"
                    p.ctx["prefix"] = prefix
                p.ctx.update(prev=prev, dist=str(dist), line_kw=kw, parent_kw=parent_kw,
                             free=kw if free and wi == 1 else None, role=role)
        _set_context(al.children, kw)


# ----------------------------------------------------------------- naming
HINTS = {
    "dot1q": "vlan", "vlan": "vlan", "vlan-id": "vlan", "forwarding": "vrf", "vrf": "vrf",
    "address": "ip_address", "remote-as": "remote_as", "local-as": "local_as",
    "neighbor": "neighbor", "mtu": "mtu", "bandwidth": "bandwidth", "rd": "rd",
    "import": "rt_import", "export": "rt_export", "both": "route_target",
    "hostname": "hostname", "bgp": "asn", "area": "area", "ospf": "ospf_process",
    "priority": "priority", "standby": "hsrp_group", "vrrp": "vrrp_group",
    "helper-address": "helper_address", "allowed": "allowed_vlans", "native": "native_vlan",
    "channel-group": "channel_group", "bundle": "bundle_id", "id": "id", "metric": "metric",
    "cost": "cost", "weight": "weight", "route-policy": "route_policy",
    "route-map": "route_map", "prefix-list": "prefix_list", "access-group": "access_group",
    "access-class": "access_class", "nameif": "nameif", "speed": "speed", "duplex": "duplex",
    "vni": "vni", "member": "member", "group": "group", "instance": "instance",
}
HINTS_BY_LINE = {("service-policy", "input"): "policy_in",
                 ("service-policy", "output"): "policy_out"}
PREFIX_HINTS = {"vlan": "vlan", "loopback": "loopback_id", "bundle-ether": "bundle_id",
                "port-channel": "port_channel", "bvi": "bvi_id", "bdi": "bdi_id",
                "tunnel": "tunnel_id"}
_RESERVED = {"and", "or", "not", "in", "is", "if", "else", "elif", "for", "endfor", "endif",
             "true", "false", "none", "loop", "self", "range", "block", "macro"}


def ident(text: str) -> str:
    s = re.sub(r"[^0-9a-z_]+", "_", text.lower()).strip("_") or "value"
    if s[0].isdigit():
        s = "v_" + s
    return s + "_" if s in _RESERVED else s


def _candidate(p: Piece, vtype: str) -> Tuple[float, str]:
    c = p.ctx
    prev, line_kw, dist = c.get("prev"), c.get("line_kw"), int(c.get("dist") or 0)
    if c.get("free"):
        return 3.0, ident(c["free"])
    if c.get("role"):
        prefix = (c.get("prefix") or "").lower()
        if c["role"] == "unit":
            return 1.0, "subinterface"
        if prefix in PREFIX_HINTS:
            return 3.0, PREFIX_HINTS[prefix]
        base = HINTS.get(prev or "", prev or line_kw or "value")
        return 2.0, ident(f"{base}_id" if base == "interface" or not prefix else f"{prefix}_id")
    if (line_kw, prev) in HINTS_BY_LINE and dist == 1:
        return 3.0, HINTS_BY_LINE[(line_kw, prev)]
    if vtype == "netmask":
        return 2.5, "netmask"
    if prev and prev.lower() in HINTS:
        name = HINTS[prev.lower()]
        if name == "ip_address" and vtype.startswith("ipv6"):
            name = "ipv6_address"
        if name == "neighbor" and vtype in ("ipv4", "ipv6"):
            name = "neighbor_ip"
        return (3.0 if dist == 1 else 2.0), name
    if prev:
        return (2.0 if dist == 1 else 1.5), ident(prev)
    if line_kw:
        return 1.0, ident(line_kw)
    return 0.0, "value"


def _name_vars(variables: List[Var]) -> None:
    for v in variables:
        if v.kind == "value":
            best = max(((_candidate(p, v.type), -i) for i, p in enumerate(v.slots)))
            v.auto_name = best[0][1]
    taken: Dict[str, List[Var]] = {}
    for v in variables:
        taken.setdefault(v.auto_name, []).append(v)
    for name, group in taken.items():
        if len(group) > 1:
            for v in group:
                ctx = v.slots[0].ctx if v.slots else {}
                parent = ctx.get("parent_kw") or ctx.get("line_kw")
                if parent and ident(parent) != name:
                    v.auto_name = ident(f"{parent}_{name}")
    seen: Dict[str, int] = {}
    for v in variables:
        base = v.auto_name
        seen[base] = seen.get(base, 0) + 1
        v.auto_name = base if seen[base] == 1 else f"{base}_{seen[base]}"
        v.name = v.auto_name


# --------------------------------------------------------------- variables
def _make_vars(lines: List[ALine], n: int, unlink: Set[str]) -> List[Var]:
    variables: List[Var] = []
    need = min(2, n)
    for al in _walk(lines):
        for w in al.words:
            for p in w.pieces:
                if not p.is_slot:
                    continue
                target = None
                if p.id not in unlink:
                    for v in variables:
                        if v.locked:
                            continue
                        ov = [e for e in range(n)
                              if v.values[e] is not None and p.values[e] is not None]
                        if len(ov) >= need and any(p.values[e] for e in ov) \
                                and all(v.values[e] == p.values[e] for e in ov):
                            target = v
                            break
                if target is None:
                    target = Var(name="", values=list(p.values), locked=p.id in unlink)
                    variables.append(target)
                else:
                    target.values = [a if a is not None else b
                                     for a, b in zip(target.values, p.values)]
                target.slots.append(p)
                if al.id not in target.line_ids:
                    target.line_ids.append(al.id)
                p.var = target
    for v in variables:
        v.type = type_of(x for x in v.values if x is not None)
    return variables


def _conditions(lines: List[ALine], parent_present: Set[int], variables: List[Var],
                flags: List[Var], n: int) -> None:
    for al in lines:
        present = al.present()
        if present != parent_present:
            def inside(v: Var) -> bool:
                return all(lid == al.id or lid.startswith(al.id + ".") for lid in v.line_ids)
            usable = [v for v in variables if v.kind == "value" and inside(v)
                      and all((v.values[e] is not None) == (e in present) for e in parent_present)
                      and all(v.values[e] for e in present)]
            if usable:
                al.cond_var, al.cond_defined = usable[0], True
            else:
                words = [p.text for w in al.words for p in w.pieces
                         if not p.is_slot and re.fullmatch(r"[a-z][a-z-]*", p.text)][:3]
                flag = Var(name=ident("_".join(words) or "enabled"), kind="flag", type="boolean",
                           values=[(e in present) if e in parent_present else None
                                   for e in range(n)], line_ids=[al.id])
                flag.auto_name = flag.name
                flags.append(flag)
                al.cond_var = flag
        _conditions(al.children, present, variables, flags, n)


def _dedupe_flags(flags: List[Var], variables: List[Var]) -> None:
    used = {v.name for v in variables}
    for f in flags:
        base, k = f.name, 1
        while f.name in used:
            k += 1
            f.name = f"{base}_{k}"
        used.add(f.name)
        f.auto_name = f.name


# --------------------------------------------------------------- rendering
def _lit(text: str) -> str:
    if any(s in text for s in ("{{", "{%", "{#")):
        return "{{ %s }}" % json.dumps(text)
    return text


def _render(lines: List[ALine], out: List[str], rows: List[dict], depth: int = 0) -> None:
    for al in lines:
        if al.cond:
            out.append("{%% if %s %%}" % al.cond)
            rows.append({"kind": "if", "expr": al.cond, "depth": depth})
        text, row_words = "", []
        for wi, w in enumerate(al.words):
            if w.optional:
                name = w.pieces[0].var.name
                text += "{%% if %s %%} {{{{ %s }}}}{%% endif +%%}" % (name, name)
                row_words.append({"glue": True, "optional": True, "pieces": [
                    {"kind": "var", "id": w.pieces[0].id, "name": name}]})
                continue
            frag = "".join("{{ %s }}" % p.var.name if p.is_slot else _lit(p.text)
                           for p in w.pieces)
            text += frag if wi == 0 else " " + frag
            row_words.append({"glue": False, "optional": False, "pieces": [
                {"kind": "var", "id": p.id, "name": p.var.name} if p.is_slot
                else {"kind": "lit", "id": p.id, "text": p.text} for p in w.pieces]})
        indent = al.first().indent
        out.append(indent + text)
        rows.append({"kind": "line", "id": al.id, "depth": depth, "indent": indent,
                     "words": row_words})
        _render(al.children, out, rows, depth + 1)
        if al.cond:
            out.append("{% endif %}")
            rows.append({"kind": "endif", "depth": depth})


def _typed(v: Var, value: object) -> object:
    if v.kind == "value" and v.type == "integer" and isinstance(value, str) and value:
        return int(value)
    return value


# ------------------------------------------------------------------ public
def infer(examples: List[str], name: str = "template", labels: Optional[List[str]] = None,
          overrides: Optional[Overrides] = None) -> Result:
    ov = overrides or Overrides()
    if not examples:
        raise InferError("paste at least one example")
    if len(examples) > MAX_EXAMPLES:
        raise InferError(f"at most {MAX_EXAMPLES} examples")
    trees = [parse(x) for x in examples]
    for i, t in enumerate(trees):
        if not t:
            raise InferError(f"example {i + 1} has no configuration lines")
    n = len(trees)
    labels = labels or [f"example-{i + 1}" for i in range(n)]
    findings: List[dict] = []

    aligner = _Aligner(n)
    lines = aligner.align(list(trees))
    for al in _walk(lines):
        _build_words(al, n)
    _assign_ids(lines)

    # The user's clicks: literal -> variable.
    pieces = {p.id: (al, p) for al in _walk(lines) for w in al.words for p in w.pieces}
    for pid in ov.make_variable:
        if pid in pieces and not pieces[pid][1].is_slot:
            al, p = pieces[pid]
            p.values = [p.text if nd is not None else None for nd in al.nodes]
    _set_context(lines)

    variables = _make_vars(lines, n, set(ov.unlink))
    _name_vars(variables)
    flags: List[Var] = []
    _conditions(lines, set(range(n)), variables, flags, n)
    _dedupe_flags(flags, variables)
    all_vars = variables + flags

    # Renames, applied last so names stay stable for the UI.
    by_name = {v.name: v for v in all_vars}
    for old, new in ov.rename.items():
        if old not in by_name or not new or new == old:
            continue
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", new) or new in _RESERVED:
            raise InferError(f"'{new}' is not a valid variable name (use a-z, 0-9 and _)")
        if new in by_name:
            raise InferError(f"a variable named '{new}' already exists")
        v = by_name.pop(old)
        v.name = new
        by_name[new] = v

    out: List[str] = []
    rows: List[dict] = []
    _render(lines, out, rows)
    template = "\n".join(out) + "\n"

    inputs = [{v.name: _typed(v, v.values[e]) for v in all_vars if v.values[e] is not None}
              for e in range(n)]

    env = SandboxedEnvironment(trim_blocks=True, undefined=jinja2.StrictUndefined,
                               keep_trailing_newline=True)
    roundtrip = []
    try:
        compiled = env.from_string(template)
    except jinja2.TemplateError as e:
        compiled = None
        findings.append({"rule": "CLI002", "severity": "high",
                         "message": f"generated template does not compile: {e}"})
    for e in range(n):
        want = flatten(trees[e])
        try:
            got_text = compiled.render(**inputs[e]) if compiled else ""
            got = flatten(parse(got_text))
            ok, error = got == want, None
        except jinja2.TemplateError as err:
            got, ok, error = [], False, str(err)
        diff = "" if ok else "\n".join(unified_diff(
            ["  " * d + t for d, t in want], ["  " * d + t for d, t in got],
            labels[e], "rendered", lineterm=""))
        roundtrip.append({"example": labels[e], "ok": ok, "diff": diff, "error": error})
        if not ok:
            findings.append({"rule": "CLI002", "severity": "high",
                             "message": f"{labels[e]}: rendering with its values does not "
                                        "reproduce it; see the check tab"})

    if n == 1:
        findings.append({"rule": "CLI003", "severity": "info", "message":
                         "Only one example, so nothing varies. Add more examples, or click "
                         "values in the template to make them variables."})
    for a, b in aligner.weak:
        findings.append({"rule": "CLI004", "severity": "low", "message":
                         f"Lines matched as the same line with low similarity: '{a}' and "
                         f"'{b}'. Check the template there."})
    findings.extend(_loop_findings(lines))
    known = set(pieces)
    for pid in list(ov.make_variable) + list(ov.unlink):
        if pid not in known:
            findings.append({"rule": "CLI005", "severity": "low",
                             "message": f"ignored an edit for '{pid}': no such value"})

    return Result(name, labels, template, all_vars, inputs, roundtrip, findings, rows)


def _loop_findings(lines: List[ALine]) -> List[dict]:
    out: List[dict] = []

    def sig(al: ALine) -> Tuple:
        nd = al.first()
        return tuple(shape(t) for t in (nd.tokens[:1] if nd.free_text else nd.tokens))

    def visit(block: List[ALine], parent_present: Set[int]) -> None:
        seen: Set[Tuple] = set()
        for al in block:
            if al.present() != parent_present:
                s = sig(al)
                if s not in seen and sum(sig(o) == s for o in block) > 1:
                    seen.add(s)
                    out.append({"rule": "CLI001", "severity": "medium", "message":
                                f"Lines like '{al.first().text}' appear a different number of "
                                "times across examples. They are templated as optional lines "
                                "for now; loops ({% for %}) come in a later version."})
            visit(al.children, al.present())

    visit(lines, set(range(len(lines[0].nodes))) if lines else set())
    return out
