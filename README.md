# InfraTranslate

Translates network automation representations through a structured intent
model, with no direct format-to-format conversion and no reliance on LLM guesswork.

**Current slice:** NSO service package (templates + service YANG + Python) →
Jinja2 CLI templates, a sample input for each, a variables schema and a
findings report, rendered through your own NED YANG (Cisco IOS and IOS-XR
CLI NEDs).

> **Status: early.** Output is checked against NED annotations and the tests,
> not yet against NSO's own rendering. Review generated templates before using
> them on a network.

## Requirements

- Python 3.11 or later
- Node.js 20 or later (web UI only)
- NED packages from your own NSO installation (not included, see below)

## Web UI

Drop NED packages into a library, then drop a service package to translate it.
The results page shows the NSO template next to the generated Jinja, explains
any line you click, renders it from a generated sample input, and lists findings.

```bash
cd backend && python3 -m venv .venv && .venv/bin/pip install -e '.[api,dev]' && cd ..
backend/.venv/bin/uvicorn infratranslate.api.app:app --app-dir backend --host 127.0.0.1 --port 8000
```

```bash
cd frontend && npm install && npm run dev
```

Open http://localhost:3000. NED uploads take the NED package `.tar.gz` (for a
Cisco `.signed.bin`, the `ncs-*.tar.gz` inside it); only its YANG and package
metadata are kept. Service packages can be `.tar.gz` or `.zip`, one package or
a folder of several. Uploads are stored under `local/store` (set
`INFRATRANSLATE_DATA` to move it; `INFRATRANSLATE_MAX_UPLOAD_MB` caps upload
size, default 200).

## Command line

```bash
cd backend
.venv/bin/python -m pytest
.venv/bin/infratranslate nso-to-jinja path/to/nso-package --neds path/to/neds --out out/
```

`--neds` points at a folder of unpacked NED packages
(`<package>/src/yang/tailf-ned-*.yang`, as in an NSO `packages/` directory).
For each service package you get:

| File | Contents |
|---|---|
| `templates/<template>.<ned>.j2` | Jinja2 CLI template per template × NED |
| `templates/<template>.<ned>.sample.json` | sample input that renders meaningful config |
| `vars.schema.yml` | every input the templates expect and where NSO got it |
| `REPORT.md` / `report.json` | confidence, per-line explanations, findings |

Sample inputs use the constants the service Python passes to NSO, values that
satisfy the template's conditions, and placeholders typed from the YANG. Each
sample is rendered during translation. If NSO's own values render nothing,
finding GEN003 says so: that usually means a template bug.

## Your data stays yours

NED YANG is Cisco-licensed and service packages are your own IP. None of
either is in this repository. Keep them under `local/`, which git ignores; the
web UI stores uploads there too. Test fixtures in `backend/tests/fixtures`
are synthetic, written for this project.

## Security

The API has **no authentication** and binds to `127.0.0.1`. Run it on your own
machine; do not expose it to a network. Uploaded archives are treated as
untrusted: only regular files are extracted, paths with `..`, absolute paths
and links are skipped, and sizes are capped. Service Python is parsed with
`ast`, never executed, and template previews render in a Jinja sandbox. See
[SECURITY.md](SECURITY.md) to report a vulnerability.

## Trademarks

Cisco, Cisco NSO, IOS, IOS XE and IOS XR are trademarks of Cisco Systems, Inc.
InfraTranslate is an independent project, not affiliated with or endorsed by
Cisco. It works with NED YANG you supply from your own licensed installation.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for design and decisions.

## License

[Apache License 2.0](LICENSE).
