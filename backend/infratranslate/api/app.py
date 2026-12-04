"""HTTP API for the InfraTranslate UI.

    uvicorn infratranslate.api.app:app --host 127.0.0.1 --port 8000

Also serves the built web UI (frontend/out, or INFRATRANSLATE_UI_DIR) on the
same port when it exists. Binds to localhost by default: uploaded NEDs are
Cisco-licensed and service packages are customer IP.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

import jinja2
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from jinja2.sandbox import SandboxedEnvironment
from pydantic import BaseModel

from .. import __version__
from ..cli_examples import InferError as CliInferError
from ..cli_examples import Overrides as CliOverridesModel
from ..cli_examples import infer as infer_cli
from .archives import ArchiveError
from .store import Store

app = FastAPI(title="InfraTranslate", version=__version__)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("INFRATRANSLATE_CORS",
                                 "http://localhost:3000,http://127.0.0.1:3000").split(","),
    allow_methods=["*"], allow_headers=["*"],
)
store = Store()
log = logging.getLogger("infratranslate.api")

# NED packages are ~50-75 MB; service packages are usually far smaller.
MAX_UPLOAD_BYTES = int(os.environ.get("INFRATRANSLATE_MAX_UPLOAD_MB", "200")) * 1024 * 1024


async def read_limited(file: UploadFile) -> bytes:
    """Read an upload in chunks, refusing anything over the size limit."""
    chunks, total = [], 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"upload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB "
                                     "(set INFRATRANSLATE_MAX_UPLOAD_MB to change)")
        chunks.append(chunk)
    return b"".join(chunks)


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "version": __version__, "data_dir": str(store.root)}


# ------------------------------------------------------------- NED library
@app.get("/api/neds")
def list_neds() -> list:
    return store.list_neds()


@app.post("/api/neds")
async def upload_ned(file: UploadFile = File(...)) -> list:
    data = await read_limited(file)
    try:
        return store.add_ned(data, file.filename or "upload")
    except ArchiveError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001 - keep CORS headers on failures
        log.exception("NED upload failed")
        raise HTTPException(500, f"NED upload failed: {type(e).__name__}: {e}") from e


@app.delete("/api/neds/{package}")
def delete_ned(package: str) -> dict:
    if not store.delete_ned(package):
        raise HTTPException(404, "no such NED")
    return {"deleted": package}


# ------------------------------------------------------------ translations
@app.get("/api/translations")
def list_translations() -> list:
    return store.list_jobs()


@app.post("/api/translations")
async def create_translation(file: UploadFile = File(...),
                             neds: Optional[str] = Form(None)) -> dict:
    """Translate a service package. ``neds``: comma-separated NED packages to use
    in place of the newest version of each NED."""
    if not store.registry().neds:
        raise HTTPException(400, "the NED library is empty: upload a NED package first")
    data = await read_limited(file)
    pinned = [n.strip() for n in (neds or "").split(",") if n.strip()]
    try:
        doc = store.create_job(data, file.filename or "upload", pinned)
    except ArchiveError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001 - keep CORS headers on failures
        log.exception("translation failed")
        raise HTTPException(500, f"Translation failed: {type(e).__name__}: {e}") from e
    return {k: doc[k] for k in ("id", "created", "filename", "summary")}


@app.get("/api/translations/{job_id}")
def get_translation(job_id: str) -> dict:
    doc = store.get_job(job_id)
    if doc is None:
        raise HTTPException(404, "no such translation")
    return doc


@app.delete("/api/translations/{job_id}")
def delete_translation(job_id: str) -> dict:
    if not store.delete_job(job_id):
        raise HTTPException(404, "no such translation")
    return {"deleted": job_id}


@app.get("/api/translations/{job_id}/download")
def download(job_id: str):
    z = store.download_zip(job_id)
    if z is None:
        raise HTTPException(404, "no such translation")
    return FileResponse(z, media_type="application/zip",
                        filename=f"infratranslate-{job_id[:8]}.zip")


class RenderRequest(BaseModel):
    package: str
    template: str
    ned_namespace: str
    vars: Dict[str, Any] = {}


@app.post("/api/translations/{job_id}/render")
def render(job_id: str, req: RenderRequest) -> dict:
    """Render one generated template with test variables (sandboxed, strict)."""
    doc = store.get_job(job_id)
    if doc is None:
        raise HTTPException(404, "no such translation")
    jinja_text = next((o["jinja"] for p in doc["packages"] if p["package"] == req.package
                       for t in p["templates"] if t["name"] == req.template
                       for o in t["outputs"] if o["ned_namespace"] == req.ned_namespace), None)
    if jinja_text is None:
        raise HTTPException(404, "no such template output")
    env = SandboxedEnvironment(trim_blocks=True, undefined=jinja2.StrictUndefined)
    try:
        out = env.from_string(jinja_text).render(**req.vars)
    except jinja2.UndefinedError as e:
        return {"ok": False, "error": f"undefined variable: {e.message}"}
    except Exception as e:  # noqa: BLE001 - shown to the user as a render error
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "output": "\n".join(l for l in out.splitlines() if l.strip()) + "\n"}


# ---------------------------------------------------- CLI examples -> Jinja
MAX_EXAMPLE_CHARS = 2 * 1024 * 1024  # all examples together


class CliOverrides(BaseModel):
    make_variable: list[str] = []
    unlink: list[str] = []
    rename: Dict[str, str] = {}


class CliTemplateRequest(BaseModel):
    examples: list[str]
    name: str = "template"
    labels: Optional[list[str]] = None
    overrides: CliOverrides = CliOverrides()


@app.post("/api/cli-templates")
def cli_template(req: CliTemplateRequest) -> dict:
    """Infer a Jinja2 template from examples. Stateless: nothing is stored."""
    if sum(len(x) for x in req.examples) > MAX_EXAMPLE_CHARS:
        raise HTTPException(413, "examples are too large (2 MB in total)")
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", req.name).strip("-.") or "template"
    if req.labels is not None and len(req.labels) != len(req.examples):
        raise HTTPException(400, "one label per example")
    o = req.overrides
    try:
        return infer_cli(req.examples, name, req.labels,
                         CliOverridesModel(o.make_variable, o.unlink, o.rename)).to_doc()
    except CliInferError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001 - keep CORS headers on failures
        log.exception("CLI template inference failed")
        raise HTTPException(500, f"Inference failed: {type(e).__name__}: {e}") from e


# ------------------------------------------------------------------ web UI
# The UI is a static export (`npm run build` -> frontend/out). When it is
# present, serve it from this app, so the UI and API share one port and origin.
# Mounted last: the /api routes above take precedence.
def _ui_dir() -> Path | None:
    configured = os.environ.get("INFRATRANSLATE_UI_DIR")
    path = Path(configured) if configured else Path(__file__).resolve().parents[3] / "frontend" / "out"
    return path if (path / "index.html").is_file() else None


if (UI_DIR := _ui_dir()) is not None:
    app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")
    log.info("serving web UI from %s", UI_DIR)
