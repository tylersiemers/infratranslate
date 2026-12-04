"""Print a NED schema subtree with its CLI annotations.

    python -m infratranslate.tools.ned_dump <ned.yang> interface/TenGigE [--depth 4]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from ..yang.parser import parse_file
from ..yang.schema import ModuleSchema, SchemaNode

# Annotations that only affect NSO's diffing/ordering/prompting, not rendered CLI.
QUIET = {"cli-mode-name", "cli-delete-when-empty", "cli-reset-siblings", "cli-reset-container",
         "cli-diff-dependency", "cli-suppress-leafref-in-diff", "cli-remove-before-change",
         "cli-diff-delete-before", "info", "cli-incomplete-no", "cli-suppress-range"}


def show(node: SchemaNode, depth: int, indent: int = 0, out=sys.stdout) -> None:
    ann = {k: v for k, v in node.ext.items() if k not in QUIET}
    extra = ""
    if node.kind == "list":
        extra += f" key={node.keys}"
    if node.kind in ("leaf", "leaf-list"):
        extra += f" type={node.base_type()}"
    if ann:
        extra += "  " + " ".join(k if v is True else f"{k}={v!r}" for k, v in ann.items())
    out.write(f"{'  ' * indent}{node.kind} {node.name}{extra}\n")
    for u in node.unresolved:
        out.write(f"{'  ' * (indent + 1)}!! unresolved uses {u.grouping} (line {u.line})\n")
    if depth > 0:
        for c in node.children.values():
            show(c, depth - 1, indent + 1, out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("yang", type=Path)
    ap.add_argument("path", help="slash-separated schema path, e.g. interface/TenGigE")
    ap.add_argument("--depth", type=int, default=3)
    a = ap.parse_args()
    t0 = time.time()
    mod = ModuleSchema(parse_file(a.yang))
    sys.stderr.write(f"parsed {a.yang.name} ({mod.namespace}) in {time.time() - t0:.1f}s\n")
    node = mod.walk(*[p for p in a.path.split("/") if p])
    if node is None:
        sys.exit(f"path not found: {a.path}")
    show(node, a.depth)


if __name__ == "__main__":
    main()
