"""CLI examples -> Jinja2: infer a template and its variables from pasted configs.

Device-model free: works from the examples alone, for indentation-style CLI.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .infer import InferError, Overrides, Result, Var, infer

__all__ = ["infer", "InferError", "Overrides", "Result", "Var", "write_outputs"]


def write_outputs(r: Result, out: Path) -> Path:
    """<name>.j2, <name>.vars.yml, <name>.inputs/<example>.json, <name>.report.md"""
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{r.name}.j2").write_text(r.template)
    (out / f"{r.name}.vars.yml").write_text(yaml.safe_dump(r.schema(), sort_keys=False))
    inputs = out / f"{r.name}.inputs"
    inputs.mkdir(exist_ok=True)
    for label, values in zip(r.labels, r.inputs):
        (inputs / f"{label}.json").write_text(json.dumps(values, indent=2) + "\n")
    lines = [f"# {r.name}", "",
             f"Inferred from {len(r.labels)} example(s): {', '.join(r.labels)}.", "",
             f"Round trip: {sum(x['ok'] for x in r.roundtrip)}/{len(r.roundtrip)} examples "
             "reproduced exactly by rendering the template with their values.", "",
             "| Variable | Type | Required | Values |", "|---|---|---|---|"]
    for v in r.variables:
        vals = ", ".join(f"`{x}`" for x in v.values if x is not None)
        lines.append(f"| `{v.name}` | {v.type} | {'yes' if all(x is not None for x in v.values) else 'no'} | {vals} |")
    if r.findings:
        lines += ["", "## Findings", ""]
        lines += [f"- **{f['rule']}** ({f['severity']}): {f['message']}" for f in r.findings]
    for x in r.roundtrip:
        if not x["ok"]:
            lines += ["", f"## {x['example']} does not round-trip", "", "```diff",
                      x["diff"] or x["error"] or "", "```"]
    (out / f"{r.name}.report.md").write_text("\n".join(lines) + "\n")
    return out
