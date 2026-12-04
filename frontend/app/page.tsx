"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/Badge";
import { DropZone } from "@/components/DropZone";
import {
  api, bytes, confidenceClass, JobListItem, Ned, pct, severityClass, uploadFile, when,
} from "@/lib/api";

export default function Home() {
  const router = useRouter();
  const [neds, setNeds] = useState<Ned[] | null>(null);
  const [jobs, setJobs] = useState<JobListItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [nedBusy, setNedBusy] = useState<string | null>(null);
  const [nedProgress, setNedProgress] = useState<number | null>(null);
  const [pkgBusy, setPkgBusy] = useState<string | null>(null);
  const [pkgProgress, setPkgProgress] = useState<number | null>(null);
  // NED package chosen per namespace, for NEDs with several versions in the library.
  const [choice, setChoice] = useState<Record<string, string>>({});

  const refresh = useCallback(async () => {
    try {
      const [n, j] = await Promise.all([api.neds(), api.jobs()]);
      setNeds(n);
      setJobs(j);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setNeds([]);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  // NEDs with more than one version: [namespace, packages newest first].
  const byNamespace = new Map<string, Ned[]>();
  for (const n of neds ?? []) byNamespace.set(n.namespace, [...(byNamespace.get(n.namespace) ?? []), n]);
  const multiVersion = [...byNamespace.entries()].filter(([, list]) => list.length > 1);
  // The chosen package, if still in the library; else the newest.
  const picked = (ns: string, list: Ned[]) =>
    list.some((n) => n.package === choice[ns]) ? choice[ns] : list[0].package;

  async function onNed(file: File) {
    setError(null);
    setNedBusy(`Uploading ${file.name}`);
    setNedProgress(0);
    try {
      await uploadFile("/api/neds", file, (p) => {
        setNedProgress(p);
        if (p >= 1) {
          setNedBusy("Extracting NED YANG…");
          setNedProgress(null);
        }
      });
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setNedBusy(null);
      setNedProgress(null);
    }
  }

  async function onPackage(file: File) {
    setError(null);
    setPkgBusy(`Uploading ${file.name}`);
    setPkgProgress(0);
    try {
      const pinned = multiVersion.map(([ns, list]) => picked(ns, list));
      const job = await uploadFile<JobListItem>(
        "/api/translations",
        file,
        (p) => {
          setPkgProgress(p);
          if (p >= 1) {
            setPkgBusy("Translating…");
            setPkgProgress(null);
          }
        },
        pinned.length ? { neds: pinned.join(",") } : {},
      );
      router.push(`/translations/?id=${encodeURIComponent(job.id)}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setPkgBusy(null);
      setPkgProgress(null);
    }
  }

  async function removeNed(pkg: string) {
    if (!confirm(`Remove ${pkg} from the NED library?`)) return;
    try {
      await api.deleteNed(pkg);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const noNeds = neds !== null && neds.length === 0;

  return (
    <div className="space-y-8">
      {error && (
        <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
          <h2 className="text-lg font-semibold">
            <span className="mr-2 text-indigo-600">1</span>NED library
          </h2>
          <p className="mt-1 text-sm text-slate-500">
            The CLI NEDs your templates target. Upload each once; only its YANG is kept, on this machine.
          </p>
          <div className="mt-4">
            <DropZone
              title="Drop a NED package"
              hint="The Cisco download (ncs-…-cisco-iosxr-….signed.bin) or the ncs-….tar.gz inside it. Nothing in it is run."
              accept={[".signed.bin", ".bin", ".tar.gz", ".tgz"]}
              busyLabel={nedBusy}
              progress={nedProgress}
              onFile={onNed}
            />
          </div>
          <ul className="mt-4 divide-y divide-slate-100">
            {neds === null && <li className="py-3 text-sm text-slate-400">Loading…</li>}
            {noNeds && <li className="py-3 text-sm text-slate-500">No NEDs yet.</li>}
            {neds?.map((n) => (
              <li key={n.package} className="flex items-center justify-between gap-4 py-3">
                <div className="min-w-0">
                  <p className="font-medium">{n.package}</p>
                  <p className="truncate font-mono text-xs text-slate-500">{n.namespace}</p>
                  {n.versions > 1 && (
                    <p className="text-xs text-slate-500">
                      {n.default ? "newest version · used by default" : "older version · pick it when translating"}
                    </p>
                  )}
                  {n.source?.signed_bin && (
                    <p
                      className="text-xs text-slate-400"
                      title="Taken from the .signed.bin without running it. Cisco's signature was not checked."
                    >
                      from .signed.bin · signature not checked
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 items-center gap-3 text-xs text-slate-500">
                  {n.revision && <span>rev {n.revision}</span>}
                  <span>{bytes(n.size_bytes)}</span>
                  <button
                    onClick={() => removeNed(n.package)}
                    className="rounded px-2 py-1 text-slate-500 hover:bg-rose-50 hover:text-rose-700"
                    aria-label={`Remove ${n.package}`}
                  >
                    Remove
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </section>

        <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
          <h2 className="text-lg font-semibold">
            <span className="mr-2 text-indigo-600">2</span>Service package
          </h2>
          <p className="mt-1 text-sm text-slate-500">
            An NSO service package (or a repo of several). Templates, service YANG and Python are read; nothing is executed.
          </p>
          <div className="mt-4">
            <DropZone
              title="Drop a service package"
              hint=".tar.gz or .zip containing package-meta-data.xml and templates/"
              accept={[".tar.gz", ".tgz", ".zip"]}
              disabled={noNeds}
              disabledReason="Add a NED to the library first"
              busyLabel={pkgBusy}
              progress={pkgProgress}
              onFile={onPackage}
            />
          </div>
          {multiVersion.length > 0 && (
            <div className="mt-4 space-y-2">
              <p className="text-sm font-medium text-slate-700">NED versions to translate with</p>
              {multiVersion.map(([ns, list]) => (
                <label key={ns} className="flex items-center justify-between gap-3 text-sm">
                  <span className="truncate font-mono text-xs text-slate-500">{ns}</span>
                  <select
                    value={picked(ns, list)}
                    onChange={(e) => setChoice({ ...choice, [ns]: e.target.value })}
                    className="rounded-md border border-slate-300 bg-white px-2 py-1 text-sm"
                  >
                    {list.map((n) => (
                      <option key={n.package} value={n.package}>
                        {n.package}{n.default ? " (newest)" : ""}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
          )}
        </section>
      </div>

      <section className="rounded-2xl border border-slate-200 bg-white shadow-sm">
        <h2 className="border-b border-slate-100 px-6 py-4 text-lg font-semibold">Recent translations</h2>
        {jobs.length === 0 ? (
          <p className="px-6 py-6 text-sm text-slate-500">None yet.</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-6 py-2 font-medium">Upload</th>
                <th className="px-3 py-2 font-medium">Packages</th>
                <th className="px-3 py-2 font-medium">Outputs</th>
                <th className="px-3 py-2 font-medium">Confidence</th>
                <th className="px-3 py-2 font-medium">Findings</th>
                <th className="px-6 py-2 font-medium">When</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {jobs.map((j) => (
                <tr key={j.id} className="hover:bg-slate-50">
                  <td className="px-6 py-3">
                    <Link href={`/translations/?id=${encodeURIComponent(j.id)}`} className="font-medium text-indigo-700 hover:underline">
                      {j.filename}
                    </Link>
                  </td>
                  <td className="px-3 py-3">{j.summary.packages.join(", ")}</td>
                  <td className="px-3 py-3">{j.summary.outputs}</td>
                  <td className="px-3 py-3">
                    <Badge className={confidenceClass(j.summary.confidence)}>{pct(j.summary.confidence)}</Badge>
                  </td>
                  <td className="space-x-1 px-3 py-3">
                    {(["high", "medium"] as const).map(
                      (s) =>
                        j.summary.findings[s] > 0 && (
                          <Badge key={s} className={severityClass[s]}>
                            {j.summary.findings[s]} {s}
                          </Badge>
                        ),
                    )}
                  </td>
                  <td className="px-6 py-3 text-slate-500">{when(j.created)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
