"""Execution-free source integrity checks; this does not approve or install a base.

The reviewed pin belongs to package code, never to the user manifest. The archive
must be the exact canonical archive; mutable checkout metadata is not evidence.
A future installer must verify the same bytes it installs, not reopen the path
following this informational check (which would introduce a check/use race).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from ritma.errors import ValidationError

SOURCE_ID = "deepseek-harness"
COMMIT = "687f282e8625c6b8d11ff58211a90524be2e4317"
ARCHIVE_SHA256 = "157903b22c2881d3678d846755afe957a48df834e747deda805a1195ce25a146"
ARCHIVE_URL = f"https://codeload.github.com/deepseek-ai/deepseek-harness/tar.gz/{COMMIT}"
# Bound reads even for a malicious, continually growing input. No archive parser
# or package lifecycle script is run by this command.
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024


def verify_source(source: str, archive: str | Path, commit: str) -> tuple[dict | None, list[ValidationError]]:
    if source != SOURCE_ID:
        return None, [ValidationError("base", f"unknown source {source}; expected {SOURCE_ID}")]
    if commit != COMMIT:
        return None, [ValidationError("source.commit", f"expected {COMMIT}; received {commit}")]
    digest = hashlib.sha256()
    total = 0
    try:
        path = Path(archive)
        # Refuse devices, pipes and symlinks before opening, to avoid accidentally
        # consuming an interactive stream. This is an operator-owned local input,
        # not a hostile concurrent filesystem boundary.
        if path.is_symlink() or not path.is_file():
            return None, [ValidationError("source.archive", "expected a regular non-symlink archive file")]
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    return None, [ValidationError("source.archive", "archive exceeds 128 MiB limit")]
                digest.update(chunk)
    except OSError:
        return None, [ValidationError("source.archive", "cannot read archive")]
    if digest.hexdigest() != ARCHIVE_SHA256:
        return None, [ValidationError("source.archive", f"digest mismatch for expected commit {COMMIT}; expected sha256 {ARCHIVE_SHA256}")]
    return {
        "source": SOURCE_ID,
        "commit": COMMIT,
        "archive_sha256": ARCHIVE_SHA256,
        "archive_url": ARCHIVE_URL,
        "bytes": total,
        "license": "MIT",
        "source_verified": True,
        "runtime_enabled": False,
        "scope": "archive integrity only; execution requires reviewed integration",
    }, []
