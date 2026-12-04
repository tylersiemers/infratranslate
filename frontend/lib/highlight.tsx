import type { ReactNode } from "react";

/** Tiny line-level highlighters for Jinja-over-CLI and NSO template XML. */

export function highlightJinja(line: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\{#.*?#\})|(\{%.*?%\})|(\{\{.*?\}\})/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;
  while ((m = re.exec(line))) {
    if (m.index > last) out.push(<span key={k++}>{line.slice(last, m.index)}</span>);
    const cls = m[1] ? "text-slate-400 italic" : m[2] ? "text-fuchsia-700" : "text-indigo-700 font-medium";
    out.push(
      <span key={k++} className={cls}>
        {m[0]}
      </span>,
    );
    last = m.index + m[0].length;
  }
  if (last < line.length) out.push(<span key={k++}>{line.slice(last)}</span>);
  if (!out.length) out.push(<span key={0}>{" "}</span>);
  return out;
}

export function highlightXml(line: string): ReactNode[] {
  const out: ReactNode[] = [];
  // PIs, comments, tags (with attributes), NSO {expressions}
  const re = /(<\?.*?\?>)|(<!--.*?-->)|(<\/?[\w:.-]+)|(\s[\w:.-]+=)("[^"]*")|(\/?>)|(\{[^{}]*\})/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let k = 0;
  while ((m = re.exec(line))) {
    if (m.index > last) out.push(<span key={k++}>{line.slice(last, m.index)}</span>);
    if (m[1]) out.push(<span key={k++} className="text-fuchsia-700">{m[1]}</span>);
    else if (m[2]) out.push(<span key={k++} className="text-slate-400 italic">{m[2]}</span>);
    else if (m[3]) out.push(<span key={k++} className="text-sky-800">{m[3]}</span>);
    else if (m[4]) {
      out.push(<span key={k++} className="text-amber-700">{m[4]}</span>);
      out.push(<span key={k++} className="text-emerald-700">{m[5]}</span>);
    } else if (m[6]) out.push(<span key={k++} className="text-sky-800">{m[6]}</span>);
    else if (m[7]) out.push(<span key={k++} className="text-indigo-700 font-medium">{m[7]}</span>);
    last = m.index + m[0].length;
  }
  if (last < line.length) out.push(<span key={k++}>{line.slice(last)}</span>);
  if (!out.length) out.push(<span key={0}>{" "}</span>);
  return out;
}
