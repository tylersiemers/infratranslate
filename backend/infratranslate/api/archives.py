"""Safe extraction of uploaded archives.

Uploads are untrusted. Only regular files are written; absolute paths, '..'
components, links and devices are skipped; a selector limits what is kept
(for NEDs: just YANG and package metadata); total size is capped. Nothing
extracted is ever executed: service Python is only parsed with ``ast``.
"""

from __future__ import annotations

import io
import re
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable, List, Tuple

MAX_TOTAL_BYTES = 512 * 1024 * 1024

# Cisco NED downloads (.signed.bin) are a shell script, then this marker line,
# then a tar.gz holding the NED package (ncs-*.tar.gz), its signature, a
# certificate and a verify script. Only the NED package is taken.
SIGNED_BIN_MARKER = b"\n#__BEGIN_SELF_EXTRACT_ARCHIVE__#"
_SIGNED_BIN_HEADER_MAX = 64 * 1024
_SIGNED_BIN_MAX_MEMBERS = 32
_NED_PACKAGE = re.compile(r"ncs-[\w.+-]+\.(tar\.gz|tgz)")


class ArchiveError(ValueError):
    pass


def _safe_rel(name: str) -> PurePosixPath:
    p = PurePosixPath(name.replace("\\", "/"))
    if p.is_absolute() or any(part in ("..", "") for part in p.parts) or not p.parts:
        raise ArchiveError(f"unsafe path in archive: {name!r}")
    return p


def _os_junk(p: PurePosixPath) -> bool:
    """macOS archive metadata: AppleDouble '._x' files, __MACOSX/, .DS_Store."""
    return (p.name.startswith("._") or p.name == ".DS_Store"
            or any(part == "__MACOSX" for part in p.parts))


def is_signed_bin(data: bytes) -> bool:
    """A Cisco self-extracting .signed.bin, recognised by content, not name."""
    return data.startswith(b"#!") and SIGNED_BIN_MARKER in data[:_SIGNED_BIN_HEADER_MAX]


def unwrap_signed_bin(data: bytes) -> Tuple[bytes, str]:
    """Return (bytes, name) of the NED package inside a .signed.bin.

    The script is never run: the payload after the marker line is read as a
    tar.gz, and only the one ncs-*.tar.gz member is returned. The signature
    is not checked (the certificate ships inside the same file, so checking
    against it would prove nothing).
    """
    start = data.find(SIGNED_BIN_MARKER, 0, _SIGNED_BIN_HEADER_MAX)
    if not data.startswith(b"#!") or start < 0:
        raise ArchiveError("not a Cisco .signed.bin (no self-extract marker found)")
    end = data.find(b"\n", start + 1)
    if end < 0:
        raise ArchiveError(".signed.bin has no payload after its marker")
    payload = data[end + 1:]
    unknown = ("unrecognised .signed.bin layout: upload the ncs-*.tar.gz inside it instead")
    try:
        tf = tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz")
    except tarfile.TarError as e:
        raise ArchiveError(unknown) from e
    found: List[Tuple[bytes, str]] = []
    with tf:
        for i, m in enumerate(tf):
            if i >= _SIGNED_BIN_MAX_MEMBERS:
                raise ArchiveError(unknown)
            if not m.isreg():
                continue
            try:
                rel = _safe_rel(m.name.removeprefix("./"))
            except ArchiveError:
                continue
            if len(rel.parts) != 1 or not _NED_PACKAGE.fullmatch(rel.name):
                continue  # signature, certificate, README, verify script
            if m.size > MAX_TOTAL_BYTES:
                raise ArchiveError("NED package inside .signed.bin is too large")
            f = tf.extractfile(m)
            if f is not None:
                found.append((f.read(), rel.name))
    if len(found) != 1:
        raise ArchiveError(
            f".signed.bin should hold exactly one ncs-*.tar.gz NED package, found {len(found)}")
    return found[0]


def extract(data: bytes, filename: str, dest: Path,
            keep: Callable[[PurePosixPath], bool] = lambda p: True) -> List[PurePosixPath]:
    """Extract the members ``keep`` accepts into dest; return their relative paths."""
    dest.mkdir(parents=True, exist_ok=True)
    written: List[PurePosixPath] = []
    total = 0

    def write(rel: PurePosixPath, read):
        nonlocal total
        target = dest.joinpath(*rel.parts)
        blob = read()
        total += len(blob)
        if total > MAX_TOTAL_BYTES:
            raise ArchiveError("archive expands beyond the size limit")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
        written.append(rel)

    lower = filename.lower()
    if lower.endswith((".tar.gz", ".tgz", ".tar")):
        try:
            tf = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
        except tarfile.TarError as e:
            raise ArchiveError(f"not a readable tar archive: {e}") from e
        with tf:
            for m in tf:
                if not m.isreg():
                    continue  # skip dirs, symlinks, hardlinks, devices
                try:
                    rel = _safe_rel(m.name)
                except ArchiveError:
                    continue
                if not _os_junk(rel) and keep(rel):
                    f = tf.extractfile(m)
                    if f is not None:
                        write(rel, f.read)
    elif lower.endswith(".zip"):
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as e:
            raise ArchiveError(f"not a readable zip archive: {e}") from e
        with zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                # Unix symlinks in zips carry S_IFLNK in the high bits.
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    continue
                try:
                    rel = _safe_rel(info.filename)
                except ArchiveError:
                    continue
                if not _os_junk(rel) and keep(rel):
                    write(rel, lambda: zf.read(info))
    else:
        raise ArchiveError("unsupported archive type: use .tar.gz, .tgz, .tar or .zip")
    return written
