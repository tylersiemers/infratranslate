"""NSO service package -> Jinja2 CLI templates.

Pipeline (never XML -> CLI directly):

  template.xml --parse--> instance tree (+ guards, expression IR)
               --NED YANG--> CLI intent (Line tree)
               --generator--> Jinja2 text + explanations
  python/      --ast--> variable sources      --> vars.schema.yml
  lint         --> findings (template quality, separate from confidence)
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import jinja2
import yaml
from lxml import etree

from .findings import SEVERITY_ORDER, Finding
from .generators.jinja_cli import JinjaCliRenderer, explanations, render_text
from .generators.jinja_expr import ExprContext, JinjaExpr, snake, var_name
from .generators.sample_input import build_sample
from .intent.expr import Path as XPath
from .intent.expr import vars_in, walk
from .ned.cli_builder import CliBuilder
from .ned.registry import NedRegistry
from .nso.lint import lint_template
from .nso.python_vars import PythonFacts, analyze_python
from .nso.service_model import ServiceModel, load_service_model
from .nso.template import parse_template
from .nso.xpath import to_source


@dataclass
class TemplateOutput:
    template: str
    ned_namespace: str
    ned_package: Optional[str]
    file: str  # output .j2 path, relative to the package output dir
    jinja: str
    confidence: float
    explanations: list
    untranslated: List[str]
    notes: List[str]
    device_name_expr: Optional[str]
    service_paths: List[str]
    variables: List[str]
    sample_input: dict = field(default_factory=dict)
    sample_file: str = ""
    sample_render: Optional[str] = None  # CLI the sample produces
    sample_error: Optional[str] = None

    @property
    def sample_json(self) -> str:
        return json.dumps(self.sample_input, indent=2) + "\n"


@dataclass
class PackageResult:
    package: str
    source_dir: str
    service: Optional[str]
    outputs: List[TemplateOutput] = field(default_factory=list)
    findings: List[Finding] = field(default_factory=list)
    vars_schema: dict = field(default_factory=dict)

    @property
    def confidence(self) -> float:
        if not self.outputs:
            return 0.0
        return round(statistics.mean(o.confidence for o in self.outputs), 2)


def _package_name(pkg: Path) -> str:
    meta = pkg / "package-meta-data.xml"
    if meta.exists():
        root = etree.parse(str(meta)).getroot()
        for el in root:
            if isinstance(el.tag, str) and el.tag.endswith("}name"):
                return (el.text or pkg.name).strip()
    return pkg.name


def _service_paths(exprs) -> List[str]:
    out = set()
    for e in exprs:
        for x in walk(e):
            if isinstance(x, XPath) and x.absolute:
                out.add(to_source(XPath(True, tuple(type(s)(s.name) for s in x.steps))))
    return sorted(out)


def _collect_exprs(lines):
    for ln in lines:
        for l2 in ln.walk():
            for g in l2.guards:
                if g.expr is not None:
                    yield g.expr
                yield from g.negated_priors
            for t in _all_tokens(l2.tokens):
                yield from t


def _conditions_and_values(lines):
    """Guard expressions (each once, in document order) and value expressions."""
    from .intent.model import Glue, Opt, Value
    seen, conds, values = set(), [], []

    def guards(gs):
        for g in gs:
            if id(g) not in seen:
                seen.add(id(g))
                if g.expr is not None:
                    conds.append(g.expr)

    def tokens(ts):
        for t in ts:
            if isinstance(t, Value):
                parts = [p for p in t.interp.parts if not isinstance(p, str)]
                # A value that is exactly one expression takes the NED leaf's type.
                leaf = t.leaf if t.interp.is_single_expr else None
                values.extend((p, leaf) for p in parts)
            elif isinstance(t, Glue):
                tokens(t.parts)
            elif isinstance(t, Opt):
                guards(t.guards)
                tokens(t.tokens)

    for ln in lines:
        for l2 in ln.walk():
            guards(l2.guards)
            tokens(l2.tokens)
    return conds, values


def _render_sample(text: str, sample: dict):
    env = jinja2.Environment(trim_blocks=True, undefined=jinja2.StrictUndefined)
    try:
        out = env.from_string(text).render(**sample)
    except Exception as e:  # noqa: BLE001 - reported as a finding
        return None, f"{type(e).__name__}: {e}"
    return "\n".join(l for l in out.splitlines() if l.strip()) + "\n", None


def _all_tokens(tokens):
    from .intent.model import Glue, Opt, Value
    for t in tokens:
        if isinstance(t, Value):
            yield [p for p in t.interp.parts if not isinstance(p, str)]
        elif isinstance(t, Glue):
            yield from _all_tokens(t.parts)
        elif isinstance(t, Opt):
            for g in t.guards:
                if g.expr is not None:
                    yield [g.expr]
                yield list(g.negated_priors)
            yield from _all_tokens(t.tokens)


def translate_package(pkg: Path, neds: NedRegistry) -> PackageResult:
    pkg = Path(pkg)
    name = _package_name(pkg)
    yang_files = sorted((pkg / "src" / "yang").glob("*.yang"))
    service: Optional[ServiceModel] = None
    for yf in yang_files:
        try:
            sm = load_service_model(yf)
        except Exception:  # noqa: BLE001 - reported below as missing service model
            continue
        if sm.root is not None:
            service = sm
            break
    facts = analyze_python(pkg / "python") if (pkg / "python").exists() else PythonFacts()
    result = PackageResult(name, str(pkg), service.name if service else None)
    if service is None:
        result.findings.append(Finding("PKG001", "medium", "*", "No service YANG with "
                                       "ncs:servicepoint found; list/leaf shape of service "
                                       "paths is unknown, so confidence is lower."))
    for err in facts.errors:
        result.findings.append(Finding("PKG002", "medium", "*", f"Python not analyzed: {err}"))

    step_kinds = (service.step_kinds if service and service.root
                  else (lambda steps: [None] * len(steps)))
    all_vars: Dict[str, set] = {}

    for tf in sorted((pkg / "templates").glob("*.xml")):
        pt = parse_template(tf)
        result.findings.extend(lint_template(pt, facts))
        by_ns: Dict[str, list] = {}
        dev_names = []
        for d in pt.devices:
            if d.name is not None:
                dev_names.append(d.name)
            for ns, roots in d.roots.items():
                by_ns.setdefault(ns, []).extend(roots)
        if not by_ns:
            result.findings.append(Finding(
                "NSO050", "info", pt.name, "Template sets no device configuration (only the "
                "device name); nothing to translate. Likely a package skeleton."))
        for ns, roots in by_ns.items():
            module = neds.get(ns)
            if module is None:
                result.findings.append(Finding(
                    "NED001", "high", pt.name, f"No NED YANG loaded for namespace {ns}; "
                    "add the NED package to the NED directory.", roots[0].line))
                continue
            builder = CliBuilder(module)
            lines = builder.build(roots)
            for ln in (l2 for l in lines for l2 in l.walk()):
                if any("not modeled yet" in w for w in ln.explain):
                    ln.confidence = min(ln.confidence, 0.85)
            if builder.unmodeled:
                result.findings.append(Finding(
                    "NED020", "low", pt.name, "Rendered nodes carry NED annotations InfraTranslate "
                    "does not model yet: " + ", ".join(f"cli-{k} ({v}x)" for k, v in
                                                       sorted(builder.unmodeled.items())) +
                    ". Affected lines are scored 85%; check them against the device."))
            for iss in builder.issues:
                result.findings.append(Finding("NED010" if iss.kind == "not-in-ned" else "NED011",
                                               "medium", pt.name, iss.message, iss.line))
            ctx = ExprContext(step_kinds=step_kinds)
            jx = JinjaExpr(ctx)
            info = neds.info(ns)
            dev_expr = (jx.interp(dev_names[0]) if dev_names else None)
            header = [
                f"Generated by InfraTranslate from {name}/templates/{tf.name}",
                f"NED: {info.package if info else ns} ({ns})",
                f"NSO target device {to_source_interp(dev_names[0]) if dev_names else '?'}"
                " -> run against the matching inventory host",
                "Render with trim_blocks=True (the Ansible template default)",
            ]
            rendered = JinjaCliRenderer(jx).render(lines, header)
            text = render_text(rendered)
            # Self-check: the output must be valid Jinja.
            try:
                jinja2.Environment(trim_blocks=True).parse(text)
            except jinja2.TemplateSyntaxError as e:
                ctx.confidence = 0.0
                result.findings.append(Finding("GEN001", "high", pt.name,
                                               f"Generated Jinja does not parse: {e}", e.lineno))
            cmd_lines = [r.line for r in rendered if r.line is not None]
            line_conf = statistics.mean(l.confidence for l in cmd_lines) if cmd_lines else 1.0
            conf = min(ctx.confidence, line_conf)
            if any(i.kind == "unsupported-pi" for i in pt.issues):
                conf = min(conf, 0.6)
            exprs = [e for grp in _collect_exprs(lines) for e in
                     (grp if isinstance(grp, list) else [grp])]
            used = sorted({v for e in exprs for v in vars_in(e)})
            for v in used:
                all_vars.setdefault(v, set()).add(pt.name)
            short = neds.short_name(ns)
            conds, values = _conditions_and_values(lines)
            sample = build_sample(conds, values, used, facts, service)
            sample_render, sample_error = _render_sample(text, sample)
            if sample_error:
                result.findings.append(Finding(
                    "GEN002", "low", pt.name, f"The generated sample input does not render "
                    f"({sample_error}); edit the sample before using it."))
            elif not (sample_render or "").strip():
                fixed = sorted({k for k, v in sample.items() if k != "service"
                                and any(s.kind == "constant" for s in facts.sources.get(
                                    next((n for n in used if var_name(n) == k), ""), []))})
                result.findings.append(Finding(
                    "GEN003", "medium", pt.name,
                    "With the values NSO actually passes, this template renders no configuration"
                    + (f" (Python always sets {', '.join(fixed)})" if fixed else "")
                    + ". Check the conditions; the sample input reproduces this."))
            result.outputs.append(TemplateOutput(
                template=pt.name, ned_namespace=ns, ned_package=info.package if info else None,
                file=f"templates/{pt.name}.{short}.j2", jinja=text, confidence=round(conf, 2),
                explanations=explanations(rendered), untranslated=ctx.untranslated,
                notes=sorted(set(ctx.notes)), device_name_expr=dev_expr,
                service_paths=_service_paths(exprs), variables=used,
                sample_input=sample, sample_file=f"templates/{pt.name}.{short}.sample.json",
                sample_render=sample_render, sample_error=sample_error))

    result.vars_schema = _vars_schema(result, facts, service, all_vars)
    result.findings.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.template, f.line))
    return result


def to_source_interp(it) -> str:
    return "".join(p if isinstance(p, str) else "{" + to_source(p) + "}" for p in it.parts)


def _vars_schema(result: PackageResult, facts: PythonFacts, service: Optional[ServiceModel],
                 used: Dict[str, set]) -> dict:
    variables = {}
    for nso_name in sorted(used):
        srcs = facts.sources.get(nso_name, [])
        entry: dict = {"nso_name": nso_name, "used_by": sorted(used[nso_name])}
        kinds = sorted({s.kind for s in srcs}) or ["unknown"]
        entry["source"] = kinds[0] if len(kinds) == 1 else "mixed"
        entry["python"] = sorted({f"{s.file}:{s.line}: {s.expr}" for s in srcs})
        sp = sorted({s.service_path for s in srcs if s.service_path})
        if sp:
            entry["service_path"] = sp if len(sp) > 1 else sp[0]
        consts = sorted({s.constant for s in srcs if s.constant is not None})
        if consts:
            entry["nso_values"] = consts
        if "computed" in kinds:
            entry["note"] = ("Computed in the NSO service Python; supply the computed value "
                             "as an input (see 'python').")
        loops = sorted({s.loop_over for s in srcs if s.loop_over})
        if loops:
            entry["per_entry_of"] = loops
        if entry["source"] == "unknown":
            entry["note"] = "Not set by any analyzed Python; must be provided by the caller."
        variables[var_name(nso_name)] = entry
    svc_fields = {}
    for o in result.outputs:
        for p in o.service_paths:
            steps = [s.split("[")[0] for s in p.strip("/").split("/")]
            key = ".".join(snake(s) for s in steps)
            f = svc_fields.setdefault(key, {"yang_path": p, "used_by": set()})
            f["used_by"].add(o.template)
            if service and service.root:
                node = service.resolve(steps)[-1]
                if node is not None:
                    f["yang_kind"] = node.kind
                    if node.kind in ("leaf", "leaf-list"):
                        f["yang_type"] = node.base_type()
    for f in svc_fields.values():
        f["used_by"] = sorted(f["used_by"])
    return {
        "service": {
            "description": (f"The NSO service instance ({result.service}) as one dict; "
                            "YANG names snake_cased.") if result.service else
                           "NSO service instance fields referenced by the templates.",
            "fields": dict(sorted(svc_fields.items())),
        },
        "variables": variables,
    }


def write_outputs(result: PackageResult, out_dir: Path) -> Path:
    base = Path(out_dir) / result.package
    (base / "templates").mkdir(parents=True, exist_ok=True)
    for o in result.outputs:
        (base / o.file).write_text(o.jinja)
        (base / o.sample_file).write_text(o.sample_json)
    (base / "vars.schema.yml").write_text(
        "# Inputs the generated templates expect. Generated by InfraTranslate.\n"
        + yaml.safe_dump(result.vars_schema, sort_keys=False, width=100))
    report = {
        "package": result.package,
        "source": result.source_dir,
        "service": result.service,
        "confidence": result.confidence,
        "outputs": [{k: v for k, v in o.__dict__.items() if k not in ("jinja", "sample_render")}
                    for o in result.outputs],
        "findings": [f.to_dict() for f in result.findings],
    }
    (base / "report.json").write_text(json.dumps(report, indent=2))
    (base / "REPORT.md").write_text(render_report_md(result))
    return base


def render_report_md(r: PackageResult) -> str:
    lines = [f"# {r.package}: NSO templates → Jinja2", "",
             f"Overall translation confidence: **{r.confidence:.0%}**  ",
             f"Service: `{r.service or 'unknown'}`", "", "## Outputs", "",
             "| Template | NED | Jinja | Sample input | Confidence |", "|---|---|---|---|---|"]
    for o in r.outputs:
        sample = f"`{o.sample_file}`" + (" (does not render)" if o.sample_error else "")
        lines.append(f"| {o.template} | {o.ned_package or o.ned_namespace} | `{o.file}` | "
                     f"{sample} | {o.confidence:.0%} |")
    lines += ["", "## Findings", ""]
    if not r.findings:
        lines.append("None.")
    for f in r.findings:
        loc = f" (line {f.line})" if f.line else ""
        lines.append(f"- **{f.severity.upper()} {f.rule}** `{f.template}`{loc}: {f.message}")
        if f.suggestion:
            lines.append(f"  - Suggested fix: `{f.suggestion}`")
    untrans = [(o.template, u) for o in r.outputs for u in o.untranslated]
    if untrans:
        lines += ["", "## Untranslated expressions", ""]
        lines += [f"- `{t}`: {u}" for t, u in untrans]
    return "\n".join(lines) + "\n"
