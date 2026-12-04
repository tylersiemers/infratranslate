import io
import tarfile
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from infratranslate.api import app as app_module
from infratranslate.api.store import Store

FIX = Path(__file__).parent / "fixtures"


def tar_of(root: Path, arcroot: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        tf.add(root, arcname=arcroot)
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "store", Store(tmp_path))
    return TestClient(app_module.app)


def upload_ned(client):
    data = tar_of(FIX / "ned" / "test-cli-1.0", "test-cli-1.0")
    return client.post("/api/neds", files={"file": ("ncs-test-cli-1.0.tar.gz", data)})


def test_ned_library_roundtrip(client):
    assert client.get("/api/neds").json() == []
    r = upload_ned(client)
    assert r.status_code == 200, r.text
    [ned] = r.json()
    assert ned["package"] == "test-cli-1.0" and ned["namespace"] == "urn:test:ned"
    assert [n["package"] for n in client.get("/api/neds").json()] == ["test-cli-1.0"]
    assert client.delete("/api/neds/test-cli-1.0").status_code == 200
    assert client.get("/api/neds").json() == []


def test_ned_upload_without_yang_is_rejected(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("something/readme.txt", "hi")
    r = client.post("/api/neds", files={"file": ("x.zip", buf.getvalue())})
    assert r.status_code == 400 and "no NED YANG" in r.json()["detail"]


def test_translation_requires_a_ned(client):
    data = tar_of(FIX / "packages" / "demo-svc", "demo-svc")
    r = client.post("/api/translations", files={"file": ("demo-svc.tar.gz", data)})
    assert r.status_code == 400 and "NED library is empty" in r.json()["detail"]


def test_translation_flow(client):
    upload_ned(client)
    data = tar_of(FIX / "packages" / "demo-svc", "demo-svc-master")
    r = client.post("/api/translations", files={"file": ("demo-svc.tar.gz", data)})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["summary"]["packages"] == ["demo-svc"]
    assert job["summary"]["outputs"] == 3
    assert job["summary"]["findings"]["high"] >= 3

    doc = client.get(f"/api/translations/{job['id']}").json()
    [pkg] = doc["packages"]
    tpl = next(t for t in pkg["templates"] if t["name"] == "demo-interface")
    assert "<config-template" in tpl["source_xml"]
    [out] = tpl["outputs"]
    assert any("cli-prefix-key" in " ".join(e["why"]) for e in out["explanations"])
    assert pkg["example_vars"]["direction"] == "Input"  # from Python's constant

    vars_ = {"int_type": "GigabitEthernet", "int_id": "7", "policy": "None",
             "direction": "x", "service": {"description": "core"}}
    r = client.post(f"/api/translations/{job['id']}/render", json={
        "package": "demo-svc", "template": "demo-interface",
        "ned_namespace": "urn:test:ned", "vars": vars_})
    body = r.json()
    assert body["ok"] and "interface GigabitEthernet7" in body["output"]

    r = client.post(f"/api/translations/{job['id']}/render", json={
        "package": "demo-svc", "template": "demo-interface",
        "ned_namespace": "urn:test:ned", "vars": {}})
    assert not r.json()["ok"] and "undefined" in r.json()["error"]

    z = client.get(f"/api/translations/{job['id']}/download")
    assert z.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert "demo-svc/templates/demo-interface.test.j2" in names

    assert [j["id"] for j in client.get("/api/translations").json()] == [job["id"]]


def test_unsafe_archive_members_are_skipped(client, tmp_path):
    upload_ned(client)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        tf.add(FIX / "packages" / "demo-svc", arcname="pkg")
        evil = tarfile.TarInfo("../../escape.txt")
        payload = b"nope"
        evil.size = len(payload)
        tf.addfile(evil, io.BytesIO(payload))
        link = tarfile.TarInfo("pkg/templates/link.xml")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tf.addfile(link)
    r = client.post("/api/translations", files={"file": ("evil.tar.gz", buf.getvalue())})
    assert r.status_code == 200, r.text
    root = app_module.store.root
    assert not (root.parent / "escape.txt").exists()
    assert not list(root.rglob("escape.txt"))
    assert not list(root.rglob("link.xml"))


def test_bad_ids_are_404(client):
    assert client.get("/api/translations/../../etc").status_code == 404
    assert client.get("/api/translations/" + "z" * 32).status_code == 404
    assert client.delete("/api/neds/..").status_code in (404, 405)


def test_macos_metadata_files_are_ignored(client):
    """macOS tar adds AppleDouble '._x' files (binary) next to real ones."""
    upload_ned(client)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        tf.add(FIX / "packages" / "demo-svc", arcname="demo-svc")
        junk = tarfile.TarInfo("demo-svc/python/demo_svc/._main.py")
        payload = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X"
        junk.size = len(payload)
        tf.addfile(junk, io.BytesIO(payload))
    r = client.post("/api/translations", files={"file": ("demo-svc.tar.gz", buf.getvalue())})
    assert r.status_code == 200, r.text
    assert not list(app_module.store.root.rglob("._main.py"))


def test_upload_size_limit(client, monkeypatch):
    monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 1024)
    r = client.post("/api/neds", files={"file": ("big.tar.gz", b"x" * 4096)})
    assert r.status_code == 413


@pytest.fixture()
def ui_client(tmp_path, monkeypatch):
    """The app as the Docker image runs it: static UI on the same port."""
    import importlib

    ui = tmp_path / "ui"
    (ui / "translations").mkdir(parents=True)
    (ui / "index.html").write_text("<html>home</html>")
    (ui / "translations" / "index.html").write_text("<html>review</html>")
    monkeypatch.setenv("INFRATRANSLATE_UI_DIR", str(ui))
    monkeypatch.setenv("INFRATRANSLATE_DATA", str(tmp_path / "data"))
    importlib.reload(app_module)
    yield TestClient(app_module.app)
    monkeypatch.undo()
    importlib.reload(app_module)


def test_serves_ui_alongside_api(ui_client):
    assert "home" in ui_client.get("/").text
    assert "review" in ui_client.get("/translations/?id=abc").text
    assert ui_client.get("/api/health").json()["ok"] is True
    assert ui_client.get("/api/neds").json() == []
    assert ui_client.get("/no-such-page/").status_code == 404


# ---------------------------------------------------------- .signed.bin NEDs
SCRIPT = (b"#!/bin/sh\n"
          b"SKIP=$(awk '/^#__BEGIN_SELF_EXTRACT_ARCHIVE__#/ {print NR+1;exit 0;}' \"$0\")\n"
          b"echo 'must never run'; exit 0\n"
          b"#__BEGIN_SELF_EXTRACT_ARCHIVE__# Nothing, not even blank lines, below!\n")


def signed_bin(members: dict) -> bytes:
    """A synthetic Cisco-style .signed.bin: script, marker line, tar.gz payload."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, blob in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(blob)
            tf.addfile(info, io.BytesIO(blob))
    return SCRIPT + buf.getvalue()


def ned_signed_bin(**extra) -> bytes:
    ned = tar_of(FIX / "ned" / "test-cli-1.0", "test-cli-1.0")
    return signed_bin({
        "./README.signature": b"how to verify",
        "./cisco_x509_verify_release.py3": b"raise SystemExit('must never run')",
        "./ncs-6.5-test-cli-1.0.tar.gz": ned,
        "./ncs-6.5-test-cli-1.0.tar.gz.signature": b"\0" * 512,
        "./tailf.cer": b"-----BEGIN CERTIFICATE-----",
        **extra,
    })


def test_ned_upload_signed_bin(client):
    r = client.post("/api/neds", files={"file": ("ncs-6.5-test-cli-1.0.signed.bin", ned_signed_bin())})
    assert r.status_code == 200, r.text
    [ned] = r.json()
    assert ned["package"] == "test-cli-1.0"
    assert ned["source"] == {"uploaded_as": "ncs-6.5-test-cli-1.0.signed.bin",
                             "signed_bin": True, "signature_checked": False}
    # Only YANG and package metadata are kept: no script, certificate or signature.
    kept = {p.name for p in (app_module.store.neds_dir / "test-cli-1.0").rglob("*") if p.is_file()}
    assert kept == {"tailf-ned-test.yang", ".upload.json"}  # fixture has no meta-data


def test_signed_bin_recognised_by_content_not_name(client):
    r = client.post("/api/neds", files={"file": ("renamed.tar.gz", ned_signed_bin())})
    assert r.status_code == 200, r.text
    assert r.json()[0]["source"]["signed_bin"] is True


def test_tar_gz_ned_records_source(client):
    [ned] = upload_ned(client).json()
    assert ned["source"] == {"uploaded_as": "ncs-test-cli-1.0.tar.gz", "signed_bin": False}


@pytest.mark.parametrize("data, message", [
    (SCRIPT + b"not a tar.gz", "unrecognised .signed.bin layout"),
    (lambda: signed_bin({"./tailf.cer": b"x"}), "found 0"),
    (lambda: ned_signed_bin(**{"./ncs-6.5-other-cli-2.0.tar.gz": b"x"}), "found 2"),
    (lambda: signed_bin({"../ncs-6.5-test-cli-1.0.tar.gz": b"x"}), "found 0"),
])
def test_bad_signed_bin_rejected(client, data, message):
    data = data() if callable(data) else data
    r = client.post("/api/neds", files={"file": ("ned.signed.bin", data)})
    assert r.status_code == 400 and message in r.json()["detail"], r.text
    assert client.get("/api/neds").json() == []


# -------------------------------------------------- several versions of a NED
def upload_ned_version(client, version: str):
    data = tar_of(FIX / "ned" / "test-cli-1.0", f"test-cli-{version}")
    r = client.post("/api/neds", files={"file": (f"ncs-test-cli-{version}.tar.gz", data)})
    assert r.status_code == 200, r.text


def translate(client, **form):
    data = tar_of(FIX / "packages" / "demo-svc", "demo-svc")
    return client.post("/api/translations", files={"file": ("demo-svc.tar.gz", data)}, data=form)


def test_ned_versions_coexist_newest_is_default(client):
    for v in ("1.9", "1.10"):  # 1.10 is newer, though it sorts first as text
        upload_ned_version(client, v)
    neds = {n["package"]: n for n in client.get("/api/neds").json()}
    assert set(neds) == {"test-cli-1.9", "test-cli-1.10"}
    assert neds["test-cli-1.10"]["default"] and not neds["test-cli-1.9"]["default"]
    assert neds["test-cli-1.9"]["versions"] == 2

    job = client.get(f"/api/translations/{translate(client).json()['id']}").json()
    assert [n["package"] for n in job["neds"]] == ["test-cli-1.10"]


def test_translation_can_pin_a_ned_version(client):
    for v in ("1.9", "1.10"):
        upload_ned_version(client, v)
    r = translate(client, neds="test-cli-1.9")
    assert r.status_code == 200, r.text
    job = client.get(f"/api/translations/{r.json()['id']}").json()
    assert [n["package"] for n in job["neds"]] == ["test-cli-1.9"]


@pytest.mark.parametrize("neds, message", [
    ("test-cli-2.0", "no NED package 'test-cli-2.0'"),
    ("test-cli-1.9,test-cli-1.10", "same NED: choose one"),
])
def test_bad_ned_choice_is_rejected(client, neds, message):
    for v in ("1.9", "1.10"):
        upload_ned_version(client, v)
    r = translate(client, neds=neds)
    assert r.status_code == 400 and message in r.json()["detail"], r.text
    assert client.get("/api/translations").json() == []


def test_deleting_newest_falls_back_to_older(client):
    for v in ("1.9", "1.10"):
        upload_ned_version(client, v)
    assert client.delete("/api/neds/test-cli-1.10").status_code == 200
    [ned] = client.get("/api/neds").json()
    assert ned["package"] == "test-cli-1.9" and ned["default"]
