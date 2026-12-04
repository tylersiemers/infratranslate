"""File-backed storage for the NED library and translation jobs.

Layout under the data dir (default: <repo>/local/store, git-ignored):

  neds/<ned-package>/package-meta-data.xml
  neds/<ned-package>/src/yang/*.yang
  jobs/<id>/upload/...            extracted service package archive
  jobs/<id>/out/<package>/...     generated templates, vars schema, reports
  jobs/<id>/result.json           everything the UI shows
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import List, Optional

from ..engine import PackageResult, translate_package, write_outputs
from ..ned.registry import NedRegistry
from .archives import ArchiveError, extract

DEFAULT_DATA = Path(__file__).resolve().parents[3] / "local" / "store"


class Store:
    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root or os.environ.get("INFRATRANSLATE_DATA") or DEFAULT_DATA)
        self.neds_dir = self.root / "neds"
        self.jobs_dir = self.root / "jobs"
        self.neds_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    # ----------------------------------------------------------- NED library
    def registry(self) -> NedRegistry:
        return NedRegistry.discover(self.neds_dir)

    def list_neds(self) -> List[dict]:
        reg = self.registry()
        out = []
        for ns, info in reg.neds.items():
            pkg_dir = self.neds_dir / info.package
            out.append({
                "package": info.package, "namespace": ns, "module": info.module,
                "revision": info.revision,
                "yang_files": len(list((pkg_dir / "src" / "yang").glob("*.yang"))),
                "size_bytes": sum(f.stat().st_size for f in pkg_dir.rglob("*") if f.is_file()),
                "added": datetime.fromtimestamp(pkg_dir.stat().st_mtime, timezone.utc).isoformat(),
            })
        return sorted(out, key=lambda n: n["package"])

    def add_ned(self, data: bytes, filename: str) -> List[dict]:
        def keep(p: PurePosixPath) -> bool:
            parts = p.parts
            return (len(parts) == 2 and parts[1] == "package-meta-data.xml") or \
                   (len(parts) == 4 and parts[1:3] == ("src", "yang") and parts[3].endswith(".yang"))

        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            extract(data, filename, Path(tmp), keep)
            found = NedRegistry.discover(Path(tmp))
            if not found.neds:
                raise ArchiveError(
                    "no NED YANG found: expected <ned-package>/src/yang/tailf-ned-*.yang, as in "
                    "an NSO NED package (for a .signed.bin, upload the ncs-*.tar.gz inside it)")
            added = []
            for info in found.neds.values():
                target = self.neds_dir / info.package
                if target.exists():
                    shutil.rmtree(target)
                shutil.move(str(Path(tmp) / info.package), str(target))
                added.append(info.package)
        return [n for n in self.list_neds() if n["package"] in added]

    def delete_ned(self, package: str) -> bool:
        if not re.fullmatch(r"[\w.-]+", package):
            return False
        target = self.neds_dir / package
        if not target.is_dir():
            return False
        shutil.rmtree(target)
        return True

    # ------------------------------------------------------------------ jobs
    def job_dir(self, job_id: str) -> Optional[Path]:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            return None
        d = self.jobs_dir / job_id
        return d if d.is_dir() else None

    def create_job(self, data: bytes, filename: str) -> dict:
        job_id = uuid.uuid4().hex
        jd = self.jobs_dir / job_id
        upload = jd / "upload"
        try:
            extract(data, filename, upload)
            pkgs = sorted({p.parent for p in upload.rglob("package-meta-data.xml")
                           if (p.parent / "templates").is_dir()})
            if not pkgs:
                raise ArchiveError("no NSO service package found: expected a folder with "
                                   "package-meta-data.xml and templates/")
            reg = self.registry()
            results: List[PackageResult] = []
            for pkg in pkgs:
                res = translate_package(pkg, reg)
                write_outputs(res, jd / "out")
                results.append(res)
        except Exception:
            shutil.rmtree(jd, ignore_errors=True)
            raise
        doc = build_result_doc(job_id, filename, results, reg)
        (jd / "result.json").write_text(json.dumps(doc))
        return doc

    def get_job(self, job_id: str) -> Optional[dict]:
        jd = self.job_dir(job_id)
        if jd is None or not (jd / "result.json").exists():
            return None
        return json.loads((jd / "result.json").read_text())

    def list_jobs(self, limit: int = 50) -> List[dict]:
        out = []
        for jd in self.jobs_dir.iterdir():
            f = jd / "result.json"
            if f.exists():
                doc = json.loads(f.read_text())
                out.append({k: doc[k] for k in ("id", "created", "filename", "summary")})
        return sorted(out, key=lambda j: j["created"], reverse=True)[:limit]

    def delete_job(self, job_id: str) -> bool:
        jd = self.job_dir(job_id)
        if jd is None:
            return False
        shutil.rmtree(jd)
        return True

    def download_zip(self, job_id: str) -> Optional[Path]:
        jd = self.job_dir(job_id)
        if jd is None or not (jd / "out").is_dir():
            return None
        base = jd / "infratranslate-output"
        zip_path = Path(shutil.make_archive(str(base), "zip", root_dir=jd / "out"))
        return zip_path


# --------------------------------------------------------------- result doc
def _example_value(entry: dict):
    vals = entry.get("nso_values")
    if vals:
        return vals[0]
    return f"<{entry.get('nso_name', 'value')}>"


def example_vars(vars_schema: dict) -> dict:
    """Starting point for the render preview: every input with a placeholder."""
    out: dict = {}
    for name, entry in vars_schema.get("variables", {}).items():
        out[name] = _example_value(entry)
    svc: dict = {}
    for dotted, f in vars_schema.get("service", {}).get("fields", {}).items():
        parts = dotted.split(".")
        node = svc
        for p in parts[:-1]:
            node = node.setdefault(p, {})
            if not isinstance(node, dict):
                break
        else:
            kind = f.get("yang_kind")
            node[parts[-1]] = [] if kind in ("list", "leaf-list") else f"<{f['yang_path']}>"
    if svc:
        out["service"] = svc
    return out


def build_result_doc(job_id: str, filename: str, results: List[PackageResult],
                     reg: NedRegistry) -> dict:
    packages = []
    for r in results:
        pkg_dir = Path(r.source_dir)
        templates = {}
        for o in r.outputs:
            t = templates.setdefault(o.template, {"name": o.template, "outputs": []})
            t["outputs"].append({
                "ned_namespace": o.ned_namespace, "ned_package": o.ned_package,
                "file": o.file, "jinja": o.jinja, "confidence": o.confidence,
                "explanations": [{"line": n, "text": txt, "why": why}
                                 for n, txt, why in o.explanations],
                "untranslated": o.untranslated, "notes": o.notes,
                "variables": o.variables, "service_paths": o.service_paths,
                "sample_input": o.sample_input, "sample_file": o.sample_file,
                "sample_render": o.sample_render, "sample_error": o.sample_error,
            })
        for tf in sorted((pkg_dir / "templates").glob("*.xml")):
            t = templates.setdefault(tf.stem, {"name": tf.stem, "outputs": []})
            t["source_xml"] = tf.read_text(errors="replace")
            t["source_file"] = f"templates/{tf.name}"
        packages.append({
            "package": r.package, "service": r.service, "confidence": r.confidence,
            "findings": [f.to_dict() for f in r.findings],
            "vars_schema": r.vars_schema, "example_vars": example_vars(r.vars_schema),
            "templates": sorted(templates.values(), key=lambda t: t["name"]),
        })
    all_findings = [f for p in packages for f in p["findings"]]
    outputs = [o for p in packages for t in p["templates"] for o in t["outputs"]]
    return {
        "id": job_id,
        "created": datetime.now(timezone.utc).isoformat(),
        "filename": filename,
        "neds": [{"package": i.package, "namespace": ns} for ns, i in reg.neds.items()],
        "summary": {
            "packages": [p["package"] for p in packages],
            "outputs": len(outputs),
            "confidence": round(sum(o["confidence"] for o in outputs) / len(outputs), 2)
            if outputs else 0.0,
            "findings": {s: sum(f["severity"] == s for f in all_findings)
                         for s in ("high", "medium", "low", "info")},
        },
        "packages": packages,
    }
