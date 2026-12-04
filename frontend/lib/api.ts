// The production build is served by the API itself, so calls are same-origin.
// `next dev` runs on :3000 and talks to the API on :8000.
export const API_URL =
  process.env.NEXT_PUBLIC_API_URL ??
  (process.env.NODE_ENV === "development" ? "http://127.0.0.1:8000" : "");

export type Severity = "high" | "medium" | "low" | "info";

export interface Ned {
  package: string;
  namespace: string;
  module: string;
  revision: string | null;
  yang_files: number;
  size_bytes: number;
  added: string;
  source?: { uploaded_as?: string; signed_bin?: boolean; signature_checked?: boolean };
  default: boolean; // newest version of its NED: used unless a translation picks another
  versions: number; // packages in the library for this NED (namespace)
}

export interface Summary {
  packages: string[];
  outputs: number;
  confidence: number;
  findings: Record<Severity, number>;
}

export interface JobListItem {
  id: string;
  created: string;
  filename: string;
  summary: Summary;
}

export interface Finding {
  rule: string;
  severity: Severity;
  template: string;
  message: string;
  line: number;
  nso_source: string;
  suggestion: string | null;
}

export interface Explanation {
  line: number;
  text: string;
  why: string[];
}

export interface TemplateOutput {
  ned_namespace: string;
  ned_package: string | null;
  file: string;
  jinja: string;
  confidence: number;
  explanations: Explanation[];
  untranslated: string[];
  notes: string[];
  variables: string[];
  service_paths: string[];
  sample_input?: Record<string, unknown>; // absent in translations made before samples
  sample_file?: string;
  sample_render: string | null;
  sample_error: string | null;
}

export interface TemplateDoc {
  name: string;
  source_xml?: string;
  source_file?: string;
  outputs: TemplateOutput[];
}

export interface VarEntry {
  nso_name: string;
  used_by: string[];
  source: string;
  python: string[];
  service_path?: string | string[];
  nso_values?: string[];
  note?: string;
  per_entry_of?: string[];
}

export interface ServiceField {
  yang_path: string;
  used_by: string[];
  yang_kind?: string;
  yang_type?: string;
}

export interface PackageDoc {
  package: string;
  service: string | null;
  confidence: number;
  findings: Finding[];
  vars_schema: {
    service: { description: string; fields: Record<string, ServiceField> };
    variables: Record<string, VarEntry>;
  };
  example_vars: Record<string, unknown>;
  templates: TemplateDoc[];
}

export interface JobDoc extends JobListItem {
  neds: { package: string; namespace: string }[];
  packages: PackageDoc[];
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  neds: () => fetch(`${API_URL}/api/neds`, { cache: "no-store" }).then(json<Ned[]>),
  deleteNed: (pkg: string) =>
    fetch(`${API_URL}/api/neds/${encodeURIComponent(pkg)}`, { method: "DELETE" }).then(json),
  jobs: () => fetch(`${API_URL}/api/translations`, { cache: "no-store" }).then(json<JobListItem[]>),
  job: (id: string) =>
    fetch(`${API_URL}/api/translations/${encodeURIComponent(id)}`, { cache: "no-store" }).then(json<JobDoc>),
  deleteJob: (id: string) =>
    fetch(`${API_URL}/api/translations/${encodeURIComponent(id)}`, { method: "DELETE" }).then(json),
  downloadUrl: (id: string) => `${API_URL}/api/translations/${encodeURIComponent(id)}/download`,
  render: (id: string, body: { package: string; template: string; ned_namespace: string; vars: unknown }) =>
    fetch(`${API_URL}/api/translations/${encodeURIComponent(id)}/render`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(json<{ ok: boolean; output?: string; error?: string }>),
};

/** Upload with progress (fetch has no upload progress; NEDs are 50-70 MB). */
export function uploadFile<T>(
  path: string,
  file: File,
  onProgress: (fraction: number) => void,
  fields: Record<string, string> = {},
): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_URL}${path}`);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let body: any = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as T);
      else reject(new Error(body?.detail ?? `${xhr.status} ${xhr.statusText}`));
    };
    xhr.onerror = () => reject(new Error(`Cannot reach the API${API_URL ? ` at ${API_URL}` : ""}. Is it running?`));
    const form = new FormData();
    form.append("file", file);
    for (const [k, v] of Object.entries(fields)) form.append(k, v);
    xhr.send(form);
  });
}

export const pct = (x: number) => `${Math.round(x * 100)}%`;

export function confidenceClass(x: number): string {
  if (x >= 0.95) return "bg-emerald-100 text-emerald-800 ring-emerald-600/20";
  if (x >= 0.8) return "bg-amber-100 text-amber-800 ring-amber-600/20";
  return "bg-rose-100 text-rose-800 ring-rose-600/20";
}

export const severityClass: Record<Severity, string> = {
  high: "bg-rose-100 text-rose-800 ring-rose-600/20",
  medium: "bg-amber-100 text-amber-800 ring-amber-600/20",
  low: "bg-sky-100 text-sky-800 ring-sky-600/20",
  info: "bg-slate-100 text-slate-700 ring-slate-500/20",
};

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function when(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// ------------------------------------------------------------ CLI -> Jinja
export interface CliPiece {
  kind: "lit" | "var";
  id: string;
  text?: string;
  name?: string;
}
export interface CliWord {
  glue: boolean;
  optional: boolean;
  pieces: CliPiece[];
}
export type CliRow =
  | { kind: "if"; expr: string; depth: number }
  | { kind: "endif"; depth: number }
  | { kind: "line"; id: string; depth: number; indent: string; words: CliWord[] };

export interface CliVar {
  name: string;
  auto_name: string;
  kind: "value" | "flag";
  type: string;
  values: (string | boolean | null)[];
  required: boolean;
  places: string[];
  lines: string[];
}

export interface CliDoc {
  name: string;
  labels: string[];
  template: string;
  variables: CliVar[];
  inputs: Record<string, unknown>[];
  roundtrip: { example: string; ok: boolean; diff: string; error: string | null }[];
  confidence: number;
  findings: { rule: string; severity: Severity; message: string }[];
  rows: CliRow[];
  schema: unknown;
}

export interface CliOverrides {
  make_variable: string[];
  unlink: string[];
  rename: Record<string, string>; // auto name -> chosen name
}

export const cliTemplate = (body: {
  examples: string[];
  labels: string[];
  name: string;
  overrides: CliOverrides;
}) =>
  fetch(`${API_URL}/api/cli-templates`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then(json<CliDoc>);

/** Save text as a file in the browser. */
export function download(filename: string, text: string, type = "text/plain") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
