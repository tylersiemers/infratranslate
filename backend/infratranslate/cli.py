"""Command line: translate NSO service packages to Jinja2.

    python -m infratranslate.cli nso-to-jinja <package-dir>... --neds <dir> --out <dir>
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .engine import translate_package, write_outputs
from .ned.registry import NedRegistry, UnknownNedError


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="infratranslate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("nso-to-jinja", help="NSO service package(s) -> Jinja2 CLI templates")
    p.add_argument("packages", nargs="+", type=Path)
    p.add_argument("--neds", type=Path, required=True,
                   help="directory holding NED packages (<pkg>/src/yang/tailf-ned-*.yang)")
    p.add_argument("--ned", action="append", default=[], metavar="PACKAGE",
                   help="NED package to use when --neds holds several versions of one NED "
                        "(default: the newest); repeatable")
    p.add_argument("--out", type=Path, default=Path("out"))
    a = ap.parse_args(argv)

    try:
        neds = NedRegistry.discover(a.neds, use=a.ned)
    except UnknownNedError as e:
        print(e, file=sys.stderr)
        return 2
    if not neds.neds:
        print(f"no NED YANG found under {a.neds}", file=sys.stderr)
        return 2
    for ns, info in neds.neds.items():
        print(f"NED  {info.package:28} {ns}")
    worst = 0
    for pkg in a.packages:
        res = translate_package(pkg, neds)
        base = write_outputs(res, a.out)
        counts = {s: sum(f.severity == s for f in res.findings) for s in ("high", "medium")}
        print(f"PKG  {res.package:28} {len(res.outputs)} output(s), confidence "
              f"{res.confidence:.0%}, findings: {counts['high']} high / {counts['medium']} medium"
              f"  -> {base}")
        if counts["high"]:
            worst = 1
    return worst


if __name__ == "__main__":
    sys.exit(main())
