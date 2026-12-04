"""Safe extraction of uploaded archives.

Uploads are untrusted. Only regular files are written; absolute paths, '..'
components, links and devices are skipped; a selector limits what is kept
(for NEDs: just YANG and package metadata); total size is capped. Nothing
extracted is ever executed: service Python is only parsed with ``ast``.
"""

from __future__ import annotations

import io
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable, List

MAX_TOTAL_BYTES = 512 * 1024 * 1024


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
