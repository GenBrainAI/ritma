"""Bounded extraction of the pinned source; no package or lifecycle execution.

The caller supplies a private, launcher-owned parent directory. This is not an
OS isolation boundary against another process with the launcher's identity.
Verified compressed bytes are snapshotted once; extraction never reopens input.
The returned private tree is staging only, not an approved installed cache.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import os
from pathlib import Path
import shutil
import stat
import tarfile
import tempfile
import zlib

from ritma import source
from ritma.errors import ValidationError

MAX_TAR_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = 30000


def extract_source(archive: str | Path, parent: str | Path, *, commit: str, max_tar_bytes: int | None = None) -> tuple[Path | None, list[ValidationError]]:
    """Return a new mode-0700 staging tree, or a fixed diagnostic without values.

    Pin/digest constants are package-owned, never accepted from the manifest.
    Only canonical relative directory/regular-file members are admitted. Archive
    owners, modes, timestamps, links and special files are never applied.
    The launcher must set max_tar_bytes from its memory budget, reserving room
    for compressed bytes, parsing and interpreter overhead; this is a tar-byte
    cap, not a total process-memory limit. None keeps the 512 MiB default.
    """
    if commit != source.COMMIT:
        return None, [ValidationError("source.commit", f"expected {source.COMMIT}")]
    if max_tar_bytes is None:
        max_tar_bytes = MAX_TAR_BYTES
    if type(max_tar_bytes) is not int or max_tar_bytes < 1:
        return None, [ValidationError("source.max_tar_bytes", "must be a positive integer")]
    stage = None
    try:
        # O_NONBLOCK makes a raced-in FIFO fail the fstat check without blocking.
        if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_NONBLOCK"):
            raise ValueError("unsupported platform")
        fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("not regular")
            data = stream.read(source.MAX_ARCHIVE_BYTES + 1)
        if len(data) > source.MAX_ARCHIVE_BYTES:
            raise ValueError("compressed bound")
        if hashlib.sha256(data).hexdigest() != source.ARCHIVE_SHA256:
            return None, [ValidationError("source.archive", f"expected sha256 {source.ARCHIVE_SHA256} for commit {source.COMMIT}")]
        # Bound decompression before tar parses PAX/GNU metadata, not just files.
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
            raw = compressed.read(max_tar_bytes + 1)
        if len(raw) > max_tar_bytes:
            raise ValueError("expanded bound")
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            members = []
            seen = set()
            for member in tar:
                name = member.name.rstrip("/") if member.isdir() else member.name
                parts = name.split("/")
                if (len(members) >= MAX_MEMBERS or not name or name in seen
                        or any(p in ("", ".", "..") for p in parts)
                        or "\\" in name or ":" in name or "\x00" in name
                        or not (member.isdir() or member.isreg()) or member.issparse()
                        or member.size < 0):
                    raise ValueError("unsafe member")
                seen.add(name)
                members.append((member, parts))
            if not members:
                raise ValueError("empty archive")
            # Validate the entire archive before publishing even a staging tree.
            stage = Path(tempfile.mkdtemp(prefix="ritma-source-", dir=parent))
            for member, parts in members:
                target = stage.joinpath(*parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True, mode=0o700)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                payload = tar.extractfile(member)
                if payload is None:
                    raise ValueError("missing file")
                with payload, target.open("xb") as output:
                    os.chmod(target, 0o600)
                    shutil.copyfileobj(payload, output, length=1024 * 1024)
                if target.stat().st_size != member.size:
                    raise ValueError("short file")
        return stage, []
    except (OSError, ValueError, EOFError, tarfile.TarError, zlib.error):
        if stage is not None:
            try:
                shutil.rmtree(stage)
            except OSError:
                return None, [ValidationError("source.archive", "extraction refused; staging cleanup unresolved")]
        return None, [ValidationError("source.archive", "archive refused: invalid, unsafe, unsupported or over limit")]
