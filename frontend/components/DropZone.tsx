"use client";

import { useRef, useState } from "react";

interface Props {
  title: string;
  hint: string;
  accept: string[]; // file name suffixes, e.g. [".tar.gz", ".zip"]
  disabled?: boolean;
  disabledReason?: string;
  busyLabel?: string | null; // shown while uploading/processing
  progress?: number | null; // 0..1 upload progress
  onFile: (file: File) => void;
}

export function DropZone({ title, hint, accept, disabled, disabledReason, busyLabel, progress, onFile }: Props) {
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [rejected, setRejected] = useState<string | null>(null);
  const busy = Boolean(busyLabel);

  function take(files: FileList | null) {
    const f = files?.[0];
    if (!f) return;
    if (!accept.some((s) => f.name.toLowerCase().endsWith(s))) {
      setRejected(`${f.name} is not a ${accept.join(" / ")} file`);
      return;
    }
    setRejected(null);
    onFile(f);
  }

  const inactive = disabled || busy;
  return (
    <div
      role="button"
      tabIndex={inactive ? -1 : 0}
      aria-disabled={inactive}
      onClick={() => !inactive && input.current?.click()}
      onKeyDown={(e) => !inactive && (e.key === "Enter" || e.key === " ") && input.current?.click()}
      onDragOver={(e) => {
        e.preventDefault();
        if (!inactive) setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        if (!inactive) take(e.dataTransfer.files);
      }}
      className={[
        "relative flex min-h-40 flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-8 text-center transition",
        inactive ? "cursor-not-allowed border-slate-200 bg-slate-50 text-slate-400" : "cursor-pointer",
        !inactive && over ? "border-indigo-500 bg-indigo-50" : "",
        !inactive && !over ? "border-slate-300 bg-white hover:border-indigo-400 hover:bg-indigo-50/40" : "",
      ].join(" ")}
    >
      <input
        ref={input}
        type="file"
        className="hidden"
        accept={accept.join(",")}
        onChange={(e) => {
          take(e.target.files);
          e.target.value = "";
        }}
      />
      <svg aria-hidden viewBox="0 0 24 24" className="mb-3 h-8 w-8" fill="none" stroke="currentColor" strokeWidth={1.5}>
        <path strokeLinecap="round" strokeLinejoin="round" d="M12 16V4m0 0-4 4m4-4 4 4M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
      </svg>
      {busy ? (
        <>
          <p className="font-medium text-slate-700">{busyLabel}</p>
          {progress != null && (
            <div className="mt-3 h-1.5 w-56 overflow-hidden rounded-full bg-slate-200">
              <div className="h-full bg-indigo-500 transition-all" style={{ width: `${Math.round(progress * 100)}%` }} />
            </div>
          )}
        </>
      ) : (
        <>
          <p className="font-medium text-slate-800">{disabled && disabledReason ? disabledReason : title}</p>
          <p className="mt-1 text-sm text-slate-500">{hint}</p>
        </>
      )}
      {rejected && <p className="mt-3 text-sm text-rose-600">{rejected}</p>}
    </div>
  );
}
