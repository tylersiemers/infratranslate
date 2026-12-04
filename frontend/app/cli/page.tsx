"use client";

import { useMemo, useState } from "react";

import { Badge } from "@/components/Badge";
import { CodeView } from "@/components/CodeView";
import {
  CliDoc, CliOverrides, CliRow, CliVar, cliTemplate, download, pct, severityClass,
} from "@/lib/api";
import { highlightJinja } from "@/lib/highlight";

type Example = { label: string; text: string };
type Tab = "template" | "variables" | "inputs" | "check";

const NO_EDITS: CliOverrides = { make_variable: [], unlink: [], rename: {} };

// Distinct, readable chip colours; a variable keeps its colour by position.
const COLORS = [
  "bg-indigo-100 text-indigo-800 ring-indigo-300",
  "bg-emerald-100 text-emerald-800 ring-emerald-300",
  "bg-amber-100 text-amber-900 ring-amber-300",
  "bg-sky-100 text-sky-800 ring-sky-300",
  "bg-rose-100 text-rose-800 ring-rose-300",
  "bg-violet-100 text-violet-800 ring-violet-300",
  "bg-lime-100 text-lime-900 ring-lime-300",
  "bg-cyan-100 text-cyan-800 ring-cyan-300",
  "bg-orange-100 text-orange-900 ring-orange-300",
  "bg-fuchsia-100 text-fuchsia-800 ring-fuchsia-300",
];

// Synthetic sample (documentation addresses), to show how it works.
const SAMPLE: Example[] = [
  {
    label: "customer-a",
    text: `interface GigabitEthernet0/0/1.100
 description Customer A circuit 1001
 encapsulation dot1q 100
 vrf forwarding CUST_A
 ip address 192.0.2.1 255.255.255.252
!`,
  },
  {
    label: "customer-b",
    text: `interface GigabitEthernet0/0/2.200
 description Customer B circuit 2002
 encapsulation dot1q 200
 vrf forwarding CUST_B
 ip address 198.51.100.1 255.255.255.252
 shutdown
!`,
  },
];

const fileLabel = (name: string) => name.replace(/\.[^.]+$/, "").replace(/[^\w.-]+/g, "-");

export default function CliPage() {
  const [name, setName] = useState("template");
  const [examples, setExamples] = useState<Example[]>([
    { label: "example-1", text: "" },
    { label: "example-2", text: "" },
  ]);
  const [edits, setEdits] = useState<CliOverrides>(NO_EDITS);
  const [doc, setDoc] = useState<CliDoc | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("template");
  const [selected, setSelected] = useState<string | null>(null); // variable name
  const [stale, setStale] = useState(false);

  async function run(next: CliOverrides, keep: string | null = selected, exs = examples) {
    const used = exs.filter((e) => e.text.trim());
    if (!used.length) {
      setError("Paste at least one example");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const d = await cliTemplate({
        examples: used.map((e) => e.text),
        labels: used.map((e, i) => e.label.trim() || `example-${i + 1}`),
        name,
        overrides: next,
      });
      setDoc(d);
      setEdits(next);
      setStale(false);
      setSelected(keep && d.variables.some((v) => v.name === keep) ? keep : null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  function editExample(i: number, patch: Partial<Example>) {
    setExamples(examples.map((e, j) => (j === i ? { ...e, ...patch } : e)));
    if (doc) setStale(true);
  }

  async function addFiles(files: FileList | null) {
    if (!files?.length) return;
    const added = await Promise.all(
      [...files].map(async (f) => ({ label: fileLabel(f.name), text: await f.text() })),
    );
    const kept = examples.filter((e) => e.text.trim());
    setExamples([...kept, ...added]);
    if (doc) setStale(true);
  }

  const colorOf = useMemo(() => {
    const m = new Map<string, string>();
    doc?.variables.forEach((v, i) => m.set(v.name, COLORS[i % COLORS.length]));
    return (n: string) => m.get(n) ?? COLORS[0];
  }, [doc]);

  // Edits. Element ids depend on the examples, so changing an example resets them.
  const makeVariable = (id: string) => run({ ...edits, make_variable: [...edits.make_variable, id] });
  const unlink = (id: string) => run({ ...edits, unlink: [...edits.unlink, id] });
  function rename(v: CliVar, to: string) {
    const clean = to.trim();
    if (!clean || clean === v.name) return;
    const r = { ...edits.rename };
    if (clean === v.auto_name) delete r[v.auto_name];
    else r[v.auto_name] = clean;
    run({ ...edits, rename: r }, clean);
  }

  const sel = doc?.variables.find((v) => v.name === selected) ?? null;
  const ok = doc ? doc.roundtrip.filter((r) => r.ok).length : 0;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">CLI examples → Jinja</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-500">
          Paste two or more examples of the same service&apos;s configuration (say, three customer
          sub-interfaces). What is the same in every example stays fixed; what differs becomes a
          variable. The template must reproduce every example from its own values. Nothing you paste is stored.
        </p>
      </div>

      {/* ------------------------------------------------------------ input */}
      <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
        <div className="flex flex-wrap items-end gap-4">
          <label className="text-sm">
            <span className="block text-xs font-medium uppercase tracking-wide text-slate-500">Template name</span>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="mt-1 w-64 rounded-md border border-slate-300 px-2 py-1.5 font-mono text-sm"
            />
          </label>
          <div className="ml-auto flex flex-wrap items-center gap-2 text-sm">
            <button
              onClick={() => {
                setExamples(SAMPLE);
                setName("sub-interface");
                if (doc) setStale(true);
              }}
              className="rounded-md px-3 py-1.5 text-slate-600 hover:bg-slate-100"
            >
              Load a sample
            </button>
            <label className="cursor-pointer rounded-md px-3 py-1.5 text-slate-600 hover:bg-slate-100">
              Add files…
              <input type="file" multiple className="hidden" onChange={(e) => addFiles(e.target.files)} />
            </label>
            <button
              onClick={() => setExamples([...examples, { label: `example-${examples.length + 1}`, text: "" }])}
              className="rounded-md px-3 py-1.5 text-slate-600 hover:bg-slate-100"
            >
              + Example
            </button>
          </div>
        </div>

        <div
          className="mt-4 grid gap-4 md:grid-cols-2 xl:grid-cols-3"
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            addFiles(e.dataTransfer.files);
          }}
        >
          {examples.map((ex, i) => (
            <div key={i} className="flex flex-col rounded-lg border border-slate-200">
              <div className="flex items-center gap-2 border-b border-slate-100 px-3 py-1.5">
                <input
                  value={ex.label}
                  onChange={(e) => editExample(i, { label: e.target.value })}
                  aria-label={`Example ${i + 1} name`}
                  className="min-w-0 flex-1 bg-transparent font-mono text-xs text-slate-600 outline-none"
                />
                {examples.length > 1 && (
                  <button
                    onClick={() => {
                      setExamples(examples.filter((_, j) => j !== i));
                      if (doc) setStale(true);
                    }}
                    className="text-xs text-slate-400 hover:text-rose-600"
                    aria-label={`Remove example ${i + 1}`}
                  >
                    Remove
                  </button>
                )}
              </div>
              <textarea
                value={ex.text}
                onChange={(e) => editExample(i, { text: e.target.value })}
                spellCheck={false}
                placeholder={"interface GigabitEthernet0/0/1.100\n description …\n encapsulation dot1q 100\n …"}
                aria-label={`Example ${i + 1}`}
                className="h-56 resize-y rounded-b-lg p-3 font-mono text-[12.5px] leading-5 outline-none"
              />
            </div>
          ))}
        </div>
        <p className="mt-2 text-xs text-slate-400">Drop .txt or .cfg files here to add them as examples.</p>

        <div className="mt-4 flex items-center gap-3">
          <button
            onClick={() => run(NO_EDITS)}
            disabled={busy}
            className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-indigo-500 disabled:opacity-50"
          >
            {busy ? "Working…" : doc ? "Rebuild template" : "Build template"}
          </button>
          {stale && (
            <span className="text-sm text-amber-700">Examples changed: rebuild to update (your edits will reset).</span>
          )}
          {error && <span className="text-sm text-rose-700">{error}</span>}
        </div>
      </section>

      {/* ----------------------------------------------------------- result */}
      {doc && (
        <section className="rounded-2xl border border-slate-200 bg-white shadow-sm">
          <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 px-6 py-4">
            <h2 className="font-mono text-base font-semibold">{doc.name}.j2</h2>
            <Badge
              className={ok === doc.roundtrip.length
                ? "bg-emerald-100 text-emerald-800 ring-emerald-600/20"
                : "bg-rose-100 text-rose-800 ring-rose-600/20"}
              title="Rendering the template with each example's values reproduces that example"
            >
              round trip {ok}/{doc.roundtrip.length}
            </Badge>
            <span className="text-sm text-slate-500">
              {doc.variables.length} variables · {doc.labels.length} examples
            </span>
            <div className="ml-auto flex gap-2 text-sm">
              <button
                onClick={() => download(`${doc.name}.j2`, doc.template)}
                className="rounded-md bg-indigo-600 px-3 py-1.5 font-medium text-white hover:bg-indigo-500"
              >
                Download .j2
              </button>
              <button
                onClick={() => download(`${doc.name}.vars.json`, JSON.stringify(doc.schema, null, 2) + "\n", "application/json")}
                className="rounded-md px-3 py-1.5 text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50"
              >
                Variables schema
              </button>
            </div>
          </div>

          <div className="flex gap-1 border-b border-slate-100 px-6" role="tablist">
            {(
              [
                ["template", "Template"],
                ["variables", `Variables (${doc.variables.length})`],
                ["inputs", "Inputs"],
                ["check", `Check${doc.findings.length ? ` (${doc.findings.length})` : ""}`],
              ] as [Tab, string][]
            ).map(([t, label]) => (
              <button
                key={t}
                role="tab"
                aria-selected={tab === t}
                onClick={() => setTab(t)}
                className={`-mb-px border-b-2 px-3 py-2.5 text-sm ${tab === t
                  ? "border-indigo-600 font-medium text-indigo-700"
                  : "border-transparent text-slate-500 hover:text-slate-800"}`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="p-6">
            {tab === "template" && (
              <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_320px]">
                <div className="space-y-4">
                  <p className="text-sm text-slate-500">
                    Click a fixed value to make it a variable. Click a variable to see its values, rename it, or unlink places.
                  </p>
                  <TemplateView
                    rows={doc.rows}
                    colorOf={colorOf}
                    selected={selected}
                    busy={busy}
                    onLiteral={makeVariable}
                    onVar={(n) => setSelected(n === selected ? null : n)}
                  />
                  <details className="text-sm">
                    <summary className="cursor-pointer text-slate-500">Jinja source</summary>
                    <div className="mt-2">
                      <CodeView text={doc.template} highlight={highlightJinja} label="Jinja template" />
                    </div>
                  </details>
                </div>
                <aside className="rounded-lg border border-slate-200 p-4 text-sm">
                  {sel ? (
                    <VarDetail v={sel} labels={doc.labels} color={colorOf(sel.name)} busy={busy}
                      onRename={(to) => rename(sel, to)} onUnlink={unlink} />
                  ) : (
                    <p className="text-slate-500">Select a variable in the template to see its values here.</p>
                  )}
                </aside>
              </div>
            )}

            {tab === "variables" && (
              <div className="overflow-auto">
                <table className="w-full text-sm">
                  <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
                    <tr>
                      <th className="py-2 pr-3 font-medium">Name</th>
                      <th className="px-3 py-2 font-medium">Type</th>
                      <th className="px-3 py-2 font-medium">Required</th>
                      <th className="px-3 py-2 font-medium">Used</th>
                      {doc.labels.map((l) => (
                        <th key={l} className="px-3 py-2 font-mono font-medium normal-case">{l}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {doc.variables.map((v) => (
                      <tr key={v.auto_name + v.kind}>
                        <td className="py-2 pr-3">
                          <RenameInput v={v} color={colorOf(v.name)} disabled={busy} onRename={(to) => rename(v, to)} />
                        </td>
                        <td className="px-3 py-2 text-slate-600">{v.type}</td>
                        <td className="px-3 py-2 text-slate-600">{v.required ? "yes" : "no"}</td>
                        <td className="px-3 py-2 text-slate-600">
                          {v.kind === "flag" ? "condition" : `${v.places.length} place${v.places.length > 1 ? "s" : ""}`}
                        </td>
                        {v.values.map((x, i) => (
                          <td key={i} className="px-3 py-2 font-mono text-xs">
                            {x === null ? <span className="text-slate-300">not set</span> : String(x)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {tab === "inputs" && (
              <div className="grid gap-4 lg:grid-cols-2">
                {doc.inputs.map((inp, i) => {
                  const text = JSON.stringify(inp, null, 2) + "\n";
                  return (
                    <div key={i}>
                      <div className="mb-1 flex items-center justify-between text-sm">
                        <span className="font-mono text-slate-600">{doc.labels[i]}.json</span>
                        <button
                          onClick={() => download(`${doc.labels[i]}.json`, text, "application/json")}
                          className="text-indigo-700 hover:underline"
                        >
                          Download
                        </button>
                      </div>
                      <CodeView text={text} highlight={(l) => [l]} label={`Input for ${doc.labels[i]}`} />
                    </div>
                  );
                })}
              </div>
            )}

            {tab === "check" && (
              <div className="space-y-6">
                <ul className="space-y-2">
                  {doc.roundtrip.map((r) => (
                    <li key={r.example} className="text-sm">
                      <span className={r.ok ? "text-emerald-700" : "text-rose-700"}>{r.ok ? "✓" : "✗"}</span>{" "}
                      <span className="font-mono">{r.example}</span>{" "}
                      <span className="text-slate-500">
                        {r.ok ? "reproduced exactly from its values" : "not reproduced"}
                      </span>
                      {!r.ok && (
                        <pre className="mt-2 overflow-auto rounded-lg bg-slate-50 p-3 font-mono text-xs">{r.diff || r.error}</pre>
                      )}
                    </li>
                  ))}
                </ul>
                {doc.findings.length > 0 && (
                  <ul className="space-y-2">
                    {doc.findings.map((f, i) => (
                      <li key={i} className="flex items-start gap-2 text-sm">
                        <Badge className={severityClass[f.severity]}>{f.rule}</Badge>
                        <span className="text-slate-700">{f.message}</span>
                      </li>
                    ))}
                  </ul>
                )}
                <p className="text-xs text-slate-400">Confidence {pct(doc.confidence)}: the share of examples the template reproduces.</p>
              </div>
            )}
          </div>
        </section>
      )}
    </div>
  );
}

function TemplateView({ rows, colorOf, selected, busy, onLiteral, onVar }: {
  rows: CliRow[];
  colorOf: (n: string) => string;
  selected: string | null;
  busy: boolean;
  onLiteral: (id: string) => void;
  onVar: (name: string) => void;
}) {
  return (
    <div className={`overflow-auto rounded-lg border border-slate-200 bg-white py-2 font-mono text-[12.5px] leading-6 ${busy ? "opacity-60" : ""}`}>
      {rows.map((row, i) => {
        if (row.kind !== "line") {
          return (
            <div key={i} className="whitespace-pre px-4 text-violet-700">
              {row.kind === "if" ? `{% if ${row.expr} %}` : "{% endif %}"}
            </div>
          );
        }
        return (
          <div key={i} className="whitespace-pre px-4">
            {row.indent}
            {row.words.map((w, wi) => (
              <span key={wi}>
                {wi > 0 && !w.glue && " "}
                {w.optional && " "}
                {w.pieces.map((p) =>
                  p.kind === "lit" ? (
                    <span
                      key={p.id}
                      onClick={() => !busy && onLiteral(p.id)}
                      title="Make this a variable"
                      className="cursor-pointer rounded hover:bg-indigo-50 hover:underline hover:decoration-dotted"
                    >
                      {p.text}
                    </span>
                  ) : (
                    <button
                      key={p.id}
                      onClick={() => onVar(p.name!)}
                      title={w.optional ? `${p.name} (left out when empty)` : p.name}
                      className={`rounded px-1 ring-1 ${colorOf(p.name!)} ${selected === p.name ? "ring-2" : ""} ${w.optional ? "border border-dashed border-current" : ""}`}
                    >
                      {p.name}
                    </button>
                  ),
                )}
              </span>
            ))}
          </div>
        );
      })}
    </div>
  );
}

function RenameInput({ v, color, disabled, onRename }: {
  v: CliVar;
  color: string;
  disabled: boolean;
  onRename: (to: string) => void;
}) {
  return (
    <input
      key={v.name}
      defaultValue={v.name}
      disabled={disabled}
      onBlur={(e) => onRename(e.target.value)}
      onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
      aria-label={`Rename ${v.name}`}
      className={`w-48 rounded px-1.5 py-0.5 font-mono text-xs ring-1 ${color}`}
    />
  );
}

function VarDetail({ v, labels, color, busy, onRename, onUnlink }: {
  v: CliVar;
  labels: string[];
  color: string;
  busy: boolean;
  onRename: (to: string) => void;
  onUnlink: (id: string) => void;
}) {
  return (
    <div className="space-y-4">
      <div>
        <RenameInput key={v.name} v={v} color={color} disabled={busy} onRename={onRename} />
        <p className="mt-1 text-xs text-slate-500">
          {v.type} · {v.required ? "required" : "optional"}
          {v.name !== v.auto_name && ` · suggested name: ${v.auto_name}`}
        </p>
      </div>
      <table className="w-full text-xs">
        <tbody className="divide-y divide-slate-100">
          {labels.map((l, i) => (
            <tr key={l}>
              <td className="py-1 pr-2 font-mono text-slate-500">{l}</td>
              <td className="py-1 font-mono">
                {v.values[i] === null ? <span className="text-slate-300">not set</span> : String(v.values[i])}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {v.kind === "flag" && (
        <p className="text-xs text-slate-500">True for the examples that have this line.</p>
      )}
      {v.places.length > 1 && (
        <div>
          <p className="text-xs font-medium text-slate-600">
            Linked in {v.places.length} places (the same value in every example).
          </p>
          <ul className="mt-1 space-y-1">
            {v.places.map((id, i) => (
              <li key={id} className="flex items-center justify-between text-xs">
                <span className="text-slate-500">place {i + 1} · line {id.split(":")[0]}</span>
                {i > 0 && (
                  <button disabled={busy} onClick={() => onUnlink(id)} className="text-indigo-700 hover:underline">
                    Unlink
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
