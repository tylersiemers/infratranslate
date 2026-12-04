# Security

## Intended use

InfraTranslate is a local tool. The API has no authentication or user
separation and binds to `127.0.0.1` by default. Do not expose it to a network
or run it as a shared service without putting authentication in front of it.
With Docker, publish the port to localhost only (`-p 127.0.0.1:8000:8000`, as
in `compose.yaml`); a bare `-p 8000:8000` listens on every interface.

The Docker image contains no NED or customer data, runs as a non-root user,
and keeps uploads in the `/data` volume.

## What it protects against

- **Archive uploads** are untrusted: only regular files are extracted; absolute
  paths, `..` components, symlinks, hardlinks and device files are skipped;
  macOS metadata entries are dropped; uploads and extracted sizes are capped.
- **Cisco `.signed.bin` NED downloads** are self-extracting shell scripts.
  They are never run: the payload after the script is read as a tar.gz and
  only the single `ncs-*.tar.gz` NED package is taken from it. The bundled
  verify script, certificate and signature are discarded, and the signature
  is not checked.
- **Service Python** inside NSO packages is parsed with `ast` and never
  imported or executed.
- **Template previews** render in Jinja's `SandboxedEnvironment`.
- **CORS** allows only the local web UI origins
  (`INFRATRANSLATE_CORS` to change).

## Reporting a vulnerability

Please report security issues privately via GitHub's
[private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
on this repository, not in a public issue.
