"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";

import { Badge } from "@/components/Badge";
import { CodeView } from "@/components/CodeView";
import {
  api, confidenceClass, Finding, JobDoc, PackageDoc, pct, Severity, severityClass, TemplateDoc,
  TemplateOutput, when,
} from "@/lib/api";
import { highlightJinja, highlightXml } from "@/lib/highlight";

type Selection = { template: string; ned: string } | "findings";
type Tab = "translation" | "render" | "variables" | "findings";

const jinjaVar = (nso: string) => nso.replace(/[^0-9A-Za-z_]/g, "_").toLowerCase();
const nedShort = (o: TemplateOutput) => (o.ned_package ?? o.ned_namespace).replace(/-cli-[\d.]+$/, "");

// Static export: the job id is a query parameter (/translations/?id=...), so
// the UI can be served as plain files by the API or any static host.
export default function TranslationPage() {
  return (
    <Suspense fallback={<p className="text-slate-500">Loading…</p>}>
      <Translation />
    </Suspense>
  );
}

function Translation() {
  const id = useSearchParams().get("id") ?? "";
  const [doc, setDoc] = useState<JobDoc | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pkgIdx, setPkgIdx] = useState(0);
  const [sel, setSel] = useState<Selection | null>(null);

  useEffect(() => {
    if (!id) {
      setError("no translation id in the address");
      return;
    }
    api.job(id).then(setDoc, (e) => setError(e instanceof Error ? e.message : String(e)));
  }, [id]);

  const pkg: PackageDoc | undefined = doc?.packages[pkgIdx];

  // Default selection: first template with output.
  useEffect(() => {
    if (!pkg) return;
    const first = pkg.templates.find((t) => t.outputs.length);
    setSel(first ? { template: first.name, ned: first.outputs[0].ned_namespace } : "findings");
  }, [pkg]);

  if (error) return <p className="text-rose-700">Could not load translation: {error}</p>;
  if (!doc || !pkg || !sel) return <p className="text-slate-500">Loading…</p>;

  const s = doc.summary;
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <Link href="/" className="text-sm text-indigo-700 hover:underline">← All translations</Link>
          <h1 className="mt-1 text-xl font-semibold">{doc.filename}</h1>
          <p className="text-sm text-slate-500">
            {when(doc.created)} · NEDs: {doc.neds.map((n) => n.package).join(", ")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge className={confidenceClass(s.confidence)} title="Mean translation confidence">
            {pct(s.confidence)} confidence
          </Badge>
          <Badge className="bg-slate-100 text-slate-700 ring-slate-500/20">{s.outputs} templates</Badge>
          {(["high", "medium", "low"] as Severity[]).map(
            (k) => s.findings[k] > 0 && (
              <Badge key={k} className={severityClass[k]}>{s.findings[k]} {k}</Badge>
            ),
          )}
          <a
            href={api.downloadUrl(doc.id)}
            className="ml-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-indigo-700"
          >
            Download .zip
          </a>
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
        <Sidebar doc={doc} pkg={pkg} pkgIdx={pkgIdx} setPkgIdx={setPkgIdx} sel={sel} setSel={setSel} />
        {sel === "findings" ? (
          <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
            <h2 className="mb-4 text-lg font-semibold">All findings · {pkg.package}</h2>
            <Findings findings={pkg.findings} showTemplate />
          </section>
        ) : (
          <TemplatePanel
            key={`${pkg.package}/${sel.template}/${sel.ned}`}
            jobId={doc.id}
            pkg={pkg}
            template={pkg.templates.find((t) => t.name === sel.template)!}
            ned={sel.ned}
          />
        )}
      </div>
    </div>
  );
}

function Sidebar({ doc, pkg, pkgIdx, setPkgIdx, sel, setSel }: {
  doc: JobDoc; pkg: PackageDoc; pkgIdx: number; setPkgIdx: (i: number) => void;
  sel: Selection; setSel: (s: Selection) => void;
}) {
  return (
    <aside className="space-y-4">
      {doc.packages.length > 1 && (
        <select
          value={pkgIdx}
          onChange={(e) => setPkgIdx(Number(e.target.value))}
          className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
          aria-label="Package"
        >
          {doc.packages.map((p, i) => <option key={p.package} value={i}>{p.package}</option>)}
        </select>
      )}
      <nav className="rounded-2xl border border-slate-200 bg-white p-2 shadow-sm">
        <button
          onClick={() => setSel("findings")}
          className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm ${
            sel === "findings" ? "bg-indigo-50 font-medium text-indigo-900" : "hover:bg-slate-50"}`}
        >
          All findings
          <span className="text-xs text-slate-500">{pkg.findings.length}</span>
        </button>
        <p className="px-3 pt-3 pb-1 text-xs font-medium uppercase tracking-wide text-slate-500">
          Templates · {pkg.package}
        </p>
        <ul className="space-y-0.5">
          {pkg.templates.map((t) => (
            <li key={t.name} className="rounded-lg px-3 py-2">
              <p className={`truncate text-sm ${t.outputs.length ? "" : "text-slate-400"}`} title={t.name}>
                {t.name}
              </p>
              {t.outputs.length === 0 && <p className="text-xs text-slate-400">no device config</p>}
              <div className="mt-1 flex flex-wrap gap-1">
                {t.outputs.map((o) => {
                  const active = sel !== "findings" && sel.template === t.name && sel.ned === o.ned_namespace;
                  return (
                    <button
                      key={o.ned_namespace}
                      onClick={() => setSel({ template: t.name, ned: o.ned_namespace })}
                      className={`rounded-md px-2 py-0.5 text-xs ring-1 ring-inset ${
                        active ? "bg-indigo-600 text-white ring-indigo-600" : "bg-white text-slate-700 ring-slate-300 hover:bg-slate-50"}`}
                    >
                      {nedShort(o)} <span className={active ? "text-indigo-100" : "text-slate-500"}>{pct(o.confidence)}</span>
                    </button>
                  );
                })}
              </div>
            </li>
          ))}
        </ul>
      </nav>
    </aside>
  );
}

function TemplatePanel({ jobId, pkg, template, ned }: {
  jobId: string; pkg: PackageDoc; template: TemplateDoc; ned: string;
}) {
  const out = template.outputs.find((o) => o.ned_namespace === ned)!;
  const [tab, setTab] = useState<Tab>("translation");
  const findings = pkg.findings.filter((f) => f.template === template.name || f.template === "*");
  const tabs: [Tab, string][] = [
    ["translation", "Translation"],
    ["render", "Render preview"],
    ["variables", `Variables (${out.variables.length})`],
    ["findings", `Findings (${findings.length})`],
  ];
  return (
    <section className="min-w-0 rounded-2xl border border-slate-200 bg-white shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-6 pt-5">
        <div className="pb-3">
          <h2 className="text-lg font-semibold">{template.name}</h2>
          <p className="text-sm text-slate-500">
            {template.source_file} → <span className="font-mono">{out.file}</span> · {out.ned_package}
          </p>
        </div>
        <Badge className={confidenceClass(out.confidence)}>{pct(out.confidence)} confidence</Badge>
        <div role="tablist" className="-mb-px flex w-full gap-6">
          {tabs.map(([k, label]) => (
            <button
              key={k}
              role="tab"
              aria-selected={tab === k}
              onClick={() => setTab(k)}
              className={`border-b-2 pb-2 text-sm ${
                tab === k ? "border-indigo-600 font-medium text-indigo-700" : "border-transparent text-slate-500 hover:text-slate-800"}`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      <div className="p-6">
        {tab === "translation" && <TranslationTab template={template} out={out} />}
        {tab === "render" && <RenderTab jobId={jobId} pkg={pkg} template={template} out={out} />}
        {tab === "variables" && <VariablesTab pkg={pkg} out={out} />}
        {tab === "findings" && <Findings findings={findings} />}
      </div>
    </section>
  );
}

function TranslationTab({ template, out }: { template: TemplateDoc; out: TemplateOutput }) {
  const byLine = useMemo(() => new Map(out.explanations.map((e) => [e.line, e])), [out]);
  const [line, setLine] = useState<number | null>(out.explanations[0]?.line ?? null);
  const exp = line != null ? byLine.get(line) : undefined;
  return (
    <div className="space-y-4">
      {(out.untranslated.length > 0 || out.notes.length > 0) && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          {out.untranslated.map((u) => <p key={u}>Untranslated: <code>{u}</code></p>)}
          {out.notes.map((n) => <p key={n}>{n}</p>)}
        </div>
      )}
      <div className="grid gap-4 2xl:grid-cols-[1fr_1fr_20rem] xl:grid-cols-2">
        <div className="min-w-0">
          <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500">NSO template</h3>
          <div className="max-h-[70vh] overflow-auto">
            <CodeView text={template.source_xml ?? ""} highlight={highlightXml} label="NSO template XML" />
          </div>
        </div>
        <div className="min-w-0">
          <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500">
            Generated Jinja2 · click a line
          </h3>
          <div className="max-h-[70vh] overflow-auto">
            <CodeView
              text={out.jinja}
              highlight={highlightJinja}
              selectable={(n) => byLine.has(n)}
              selected={line}
              onSelect={setLine}
              label="Generated Jinja2"
            />
          </div>
        </div>
        <aside className="rounded-lg border border-slate-200 bg-slate-50 p-4 xl:col-span-2 2xl:col-span-1">
          <h3 className="text-sm font-semibold">Why was this translated this way?</h3>
          {exp ? (
            <>
              <p className="mt-2 break-all rounded bg-white px-2 py-1 font-mono text-xs ring-1 ring-slate-200">
                {exp.text}
              </p>
              <ul className="mt-3 space-y-2 text-sm text-slate-700">
                {exp.why.map((w, i) => (
                  <li key={i} className="flex gap-2">
                    <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-indigo-400" />
                    <span className={w.includes("not modeled yet") ? "text-amber-800" : ""}>{w}</span>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="mt-2 text-sm text-slate-500">Click a command line in the Jinja output.</p>
          )}
        </aside>
      </div>
    </div>
  );
}

function RenderTab({ jobId, pkg, template, out }: {
  jobId: string; pkg: PackageDoc; template: TemplateDoc; out: TemplateOutput;
}) {
  // Start from the generated sample input (also shipped as <template>.sample.json).
  const initial = useMemo(() => JSON.stringify(out.sample_input ?? {}, null, 2), [out]);
  const sampleUrl = useMemo(
    () => URL.createObjectURL(new Blob([initial + "\n"], { type: "application/json" })),
    [initial],
  );
  useEffect(() => () => URL.revokeObjectURL(sampleUrl), [sampleUrl]);
  const sampleName = out.sample_file?.split("/").pop() || "sample.json";
  const [text, setText] = useState(initial);
  const [result, setResult] = useState<{ ok: boolean; output?: string; error?: string } | null>(
    // Translations made before sample inputs existed have none: start empty.
    out.sample_input === undefined ? null
      : out.sample_error ? { ok: false, error: out.sample_error } : { ok: true, output: out.sample_render ?? "" },
  );
  const [busy, setBusy] = useState(false);

  async function run() {
    let vars: unknown;
    try {
      vars = JSON.parse(text);
    } catch (e) {
      setResult({ ok: false, error: `Variables are not valid JSON: ${(e as Error).message}` });
      return;
    }
    setBusy(true);
    try {
      setResult(await api.render(jobId, {
        package: pkg.package, template: template.name, ned_namespace: out.ned_namespace, vars,
      }));
    } catch (e) {
      setResult({ ok: false, error: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <div>
        <div className="mb-2 flex items-center justify-between">
          <h3 className="text-xs font-medium uppercase tracking-wide text-slate-500">
            Input variables (JSON) · generated sample
          </h3>
          <div className="flex items-center gap-3 text-xs">
            <a href={sampleUrl} download={sampleName} className="text-indigo-700 hover:underline">
              Download {sampleName}
            </a>
            <button onClick={() => setText(initial)} className="text-slate-500 hover:text-slate-800">Reset</button>
          </div>
        </div>
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
          className="h-[50vh] w-full rounded-lg border border-slate-300 p-3 font-mono text-[12.5px] focus:border-indigo-500 focus:outline-none"
          aria-label="Test variables"
        />
        <button
          onClick={run}
          disabled={busy}
          className="mt-3 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-indigo-700 disabled:opacity-50"
        >
          {busy ? "Rendering…" : "Render"}
        </button>
        <p className="mt-2 text-xs text-slate-500">
          The sample uses the constants NSO&apos;s Python sets, values that satisfy the template&apos;s
          conditions, and placeholders typed from the YANG. Rendering is strict, as in Ansible: a
          missing input is an error, not a blank.
        </p>
      </div>
      <div>
        <h3 className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500">Device CLI</h3>
        {result == null && <p className="text-sm text-slate-500">Edit the values and press Render.</p>}
        {result && !result.ok && (
          <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 font-mono text-sm text-rose-800">
            {result.error}
          </div>
        )}
        {result?.ok && !result.output?.trim() && (
          <div className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
            These values render no configuration. For the generated sample that means NSO, with
            the values its Python passes, pushes nothing from this template. See the findings.
          </div>
        )}
        {result?.ok && result.output?.trim() && (
          <CodeView text={result.output} highlight={(l) => [l || "\u00a0"]} label="Rendered CLI" />
        )}
      </div>
    </div>
  );
}

function VariablesTab({ pkg, out }: { pkg: PackageDoc; out: TemplateOutput }) {
  const vars = out.variables.map((nso) => [jinjaVar(nso), pkg.vars_schema.variables[jinjaVar(nso)]] as const);
  const fields = Object.entries(pkg.vars_schema.service.fields).filter(([, f]) =>
    out.service_paths.some((p) => p.replace(/\[.*?\]/g, "") === f.yang_path.replace(/\[.*?\]/g, "")),
  );
  const srcClass: Record<string, string> = {
    service: "bg-sky-100 text-sky-800 ring-sky-600/20",
    constant: "bg-slate-100 text-slate-700 ring-slate-500/20",
    computed: "bg-amber-100 text-amber-800 ring-amber-600/20",
    unknown: "bg-rose-100 text-rose-800 ring-rose-600/20",
    mixed: "bg-violet-100 text-violet-800 ring-violet-600/20",
  };
  return (
    <div className="space-y-8">
      <div>
        <h3 className="mb-2 text-sm font-semibold">Variables from the service Python</h3>
        {vars.length === 0 ? <p className="text-sm text-slate-500">None.</p> : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
              <tr><th className="py-2 pr-3">Jinja</th><th className="pr-3">NSO</th><th className="pr-3">Source</th><th>Where NSO got it</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100 align-top">
              {vars.map(([k, v]) => (
                <tr key={k}>
                  <td className="py-2 pr-3 font-mono text-indigo-700">{`{{ ${k} }}`}</td>
                  <td className="py-2 pr-3 font-mono">${v?.nso_name ?? k.toUpperCase()}</td>
                  <td className="py-2 pr-3"><Badge className={srcClass[v?.source ?? "unknown"]}>{v?.source ?? "unknown"}</Badge></td>
                  <td className="space-y-1 py-2 text-slate-700">
                    {v?.python.map((p) => <p key={p} className="font-mono text-xs">{p}</p>)}
                    {v?.service_path && <p className="text-xs">service path: <code>{String(v.service_path)}</code></p>}
                    {v?.nso_values && <p className="text-xs">NSO values: {v.nso_values.map((x) => <code key={x} className="mr-1">{JSON.stringify(x)}</code>)}</p>}
                    {v?.per_entry_of && <p className="text-xs">once per entry of <code>{v.per_entry_of.join(", ")}</code></p>}
                    {v?.note && <p className="text-xs text-amber-800">{v.note}</p>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <div>
        <h3 className="mb-1 text-sm font-semibold">Service fields</h3>
        <p className="mb-2 text-xs text-slate-500">{pkg.vars_schema.service.description}</p>
        {fields.length === 0 ? <p className="text-sm text-slate-500">None.</p> : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
              <tr><th className="py-2 pr-3">Jinja</th><th className="pr-3">YANG path</th><th>Kind</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {fields.map(([k, f]) => (
                <tr key={k}>
                  <td className="py-2 pr-3 font-mono text-indigo-700">service.{k}</td>
                  <td className="py-2 pr-3 font-mono">{f.yang_path}</td>
                  <td className="py-2 text-slate-600">{[f.yang_kind, f.yang_type].filter(Boolean).join(" · ") || "unknown"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function Findings({ findings, showTemplate }: { findings: Finding[]; showTemplate?: boolean }) {
  if (!findings.length) return <p className="text-sm text-slate-500">No findings.</p>;
  return (
    <ul className="space-y-3">
      {findings.map((f, i) => (
        <li key={i} className="rounded-lg border border-slate-200 p-4">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Badge className={severityClass[f.severity]}>{f.severity}</Badge>
            <span className="font-mono text-xs text-slate-500">{f.rule}</span>
            {showTemplate && <span className="font-medium">{f.template}</span>}
            {f.line > 0 && <span className="text-xs text-slate-500">line {f.line}</span>}
          </div>
          <p className="mt-2 text-sm text-slate-800">{f.message}</p>
          {f.suggestion && (
            <p className="mt-2 text-sm">
              <span className="text-slate-500">Suggested fix: </span>
              <code className="rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-800 ring-1 ring-emerald-600/20">{f.suggestion}</code>
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}
