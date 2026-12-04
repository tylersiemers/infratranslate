"""Command line: translate NSO service packages to Jinja2.

    python -m infratranslate.cli nso-to-jinja <package-dir>... --neds <dir> --out <dir>
    python -m infratranslate.cli cli-to-jinja <example>... --name <name> --out <dir>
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

    c = sub.add_parser("cli-to-jinja",
                       help="examples of one service's CLI -> Jinja2 template + variables")
    c.add_argument("examples", nargs="+", type=Path, help="one file per example")
    c.add_argument("--name", default="template", help="template name (default: template)")
    c.add_argument("--out", type=Path, default=Path("out"))
    a = ap.parse_args(argv)
    if a.cmd == "cli-to-jinja":
        return _cli_to_jinja(a)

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


def _cli_to_jinja(a) -> int:
    from .cli_examples import InferError, infer, write_outputs

    try:
        r = infer([p.read_text() for p in a.examples], a.name,
                  labels=[p.stem for p in a.examples])
    except InferError as e:
        print(e, file=sys.stderr)
        return 2
    write_outputs(r, a.out)
    ok = sum(x["ok"] for x in r.roundtrip)
    print(f"TEMPLATE {a.out / (r.name + '.j2')}: {len(r.variables)} variable(s), "
          f"round trip {ok}/{len(r.roundtrip)}")
    for f in r.findings:
        print(f"  {f['rule']} {f['severity']}: {f['message']}")
    return 0 if ok == len(r.roundtrip) else 1


if __name__ == "__main__":
    sys.exit(main())
