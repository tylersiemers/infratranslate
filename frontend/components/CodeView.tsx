"use client";

import type { ReactNode } from "react";

interface Props {
  text: string;
  highlight: (line: string) => ReactNode[];
  selectable?: (lineNo: number) => boolean;
  selected?: number | null;
  onSelect?: (lineNo: number) => void;
  label?: string;
}

/** Line-numbered code with optional clickable lines. */
export function CodeView({ text, highlight, selectable, selected, onSelect, label }: Props) {
  const lines = text.replace(/\n$/, "").split("\n");
  return (
    <div className="overflow-auto rounded-lg border border-slate-200 bg-white" aria-label={label}>
      <pre className="min-w-max py-2 font-mono text-[12.5px] leading-5">
        {lines.map((l, i) => {
          const n = i + 1;
          const can = selectable?.(n) ?? false;
          const isSel = selected === n;
          return (
            <div
              key={n}
              onClick={() => can && onSelect?.(n)}
              className={[
                "flex pr-4",
                can ? "cursor-pointer hover:bg-indigo-50" : "",
                isSel ? "bg-indigo-100 hover:bg-indigo-100" : "",
              ].join(" ")}
            >
              <span className="w-10 shrink-0 select-none pr-3 text-right text-slate-400">{n}</span>
              <code className="whitespace-pre">{highlight(l)}</code>
            </div>
          );
        })}
      </pre>
    </div>
  );
}
