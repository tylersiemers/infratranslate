# InfraTranslate

Translates network automation representations through a structured intent
model, with no direct format-to-format conversion and no reliance on LLM guesswork.

Two tools so far:

- **NSO package → Jinja:** an NSO service package (templates, service YANG,
  Python) becomes Jinja2 CLI templates, a sample input for each, a variables
  schema and a findings report, rendered through your own NED YANG (Cisco IOS
  and IOS-XR CLI NEDs).
- **CLI examples → Jinja:** paste a few examples of one service's config and
  get the Jinja2 template, its variables, and each example's values. No
  device model needed. See [CLI examples → Jinja](#cli-examples--jinja).

> **Status: early.** NSO output is checked against NED annotations and the
> tests, not yet against NSO's own rendering. Review generated templates
> before using them on a network.

## Requirements

- Docker, or Python 3.11+ and Node.js 20+ to run from source
- For NSO package → Jinja: NED packages from your own NSO installation (not
  included, see below)

## Run with Docker

One container serves the web UI and the API on one port. Run the published
image, no clone or build needed:

```bash
docker run --rm -p 127.0.0.1:8000:8000 -v infratranslate-data:/data ghcr.io/tylersiemers/infratranslate:latest
```

Then open http://127.0.0.1:8000. Images are tagged by release (`0.1.0`) and
`latest`; see [Packages](https://github.com/tylersiemers/infratranslate/pkgs/container/infratranslate).

Keep the `127.0.0.1:` in `-p`: without it Docker publishes the port on every
network interface, and the API has no authentication. Uploaded NEDs and
translations live in the `infratranslate-data` volume, never in the image.

To build from a clone instead:

```bash
docker compose up --build
```

The command line tool is in the image too:

```bash
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD":/work ghcr.io/tylersiemers/infratranslate:latest \
  infratranslate nso-to-jinja /work/pkg --neds /work/neds --out /work/out
```

## Web UI

Drop NED packages into a library, then drop a service package to translate it.
The results page shows the NSO template next to the generated Jinja, explains
any line you click, renders it from a generated sample input, and lists findings.

To run it from source, build the UI once; the API then serves it on the same
port:

```bash
cd backend && python3 -m venv .venv && .venv/bin/pip install -e '.[api,dev]' && cd ..
```

```bash
cd frontend && npm install && npm run build && cd ..
```

```bash
backend/.venv/bin/uvicorn infratranslate.api.app:app --app-dir backend --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. For UI development with hot reload, run
`npm run dev` in `frontend/` as well and open http://localhost:3000 instead.

NED uploads take either the Cisco download (`ncs-*.signed.bin`) or the NED
package `.tar.gz` inside it; only its YANG and package metadata are kept. A
`.signed.bin` is never run: the NED package is read out of it as data. Cisco's
signature on it is not checked, so download NEDs from Cisco directly.

The library can hold several versions of one NED (say `cisco-ios-cli-6.109`
and `6.116`). Translations use the newest by default; pick another version
under the service package drop zone, with `neds=<package>,...` on
`POST /api/translations`, or with `--ned <package>` on the command line. Service
packages can be `.tar.gz` or `.zip`, one package or a folder of several.
Uploads are stored under `local/store` (set `INFRATRANSLATE_DATA` to move it;
`INFRATRANSLATE_MAX_UPLOAD_MB` caps upload size, default 200).

## CLI examples → Jinja

Paste two or more examples of the same kind of config, such as three customer
sub-interfaces, on the **CLI examples → Jinja** page:

```text
interface GigabitEthernet0/0/1.100           interface GigabitEthernet0/0/2.200
 description Customer A circuit 1001          description Bank B circuit 2002
 encapsulation dot1q 100                      encapsulation dot1q 200
 vrf forwarding CUST_A                        vrf forwarding CUST_B
 ip address 10.1.1.1 255.255.255.252          ip address 10.2.2.1 255.255.255.252
                                              shutdown
```

```jinja
interface GigabitEthernet{{ interface_id }}.{{ vlan }}
 description {{ description }}
 encapsulation dot1q {{ vlan }}
 vrf forwarding {{ vrf }}
 ip address {{ ip_address }} 255.255.255.252
{% if shutdown %}
 shutdown
{% endif %}
```

- What is the same in every example stays fixed; what differs becomes a
  variable, down to part of a word (`GigabitEthernet{{ interface_id }}`).
  Free-text commands (`description`, `remark`, `name`) are one variable.
- Values that match in every example are linked into one variable (the VLAN
  above is used twice). Unlink them if that's a coincidence.
- A line or block in only some examples becomes `{% if %}`.
- Variables are named from the keywords around them and typed from their
  values (integer, IPv4, netmask, ...). Rename any of them.
- Click a fixed value to make it a variable. With a single example, that is
  how you build the template.
- Each example's values are produced as JSON, and the template must
  reproduce every example exactly from them. Anything that doesn't is shown
  as a diff.

Works with indentation-style CLI (IOS, IOS-XE, IOS-XR, NX-OS, EOS). Use
snippets of one service, not whole running-configs. Lines repeated a
different number of times across examples (3 BGP neighbours in one, 5 in
another) are templated as optional lines for now and flagged; `{% for %}`
loops are planned. Nothing you paste is stored.

From the command line, one file per example:

```bash
infratranslate cli-to-jinja customer-a.cfg customer-b.cfg customer-c.cfg --name sub-interface --out out/
```

This writes `sub-interface.j2`, `sub-interface.vars.yml`, one
`sub-interface.inputs/<example>.json` per example, and `sub-interface.report.md`.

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
machine; do not expose it to a network (with Docker, publish to
`127.0.0.1:8000` only). Uploaded archives are treated as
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
