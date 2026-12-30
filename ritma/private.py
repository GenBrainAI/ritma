"""The folders ritma creates for its own records are private."""
from __future__ import annotations

import errno
import io
import os
import stat
from pathlib import Path
from typing import IO


def private_dirs(path: str | Path) -> Path:
    """Create each missing level of ``path`` 0700, top down and without recursion (``mkdir -p`` with a mode).

    Path.mkdir(parents=True, mode=...) applies the mode to the last level only, so ~/.ritma, runs/ and .ritma/bench
    came out 0755 under umask 022, whichever writer made them first. A level that already exists keeps its mode and
    type: ritma never chmods a folder it did not create, and a symlinked level is followed. A file
    in the way raises an OSError, as before; it is FileExistsError now where it was NotADirectoryError."""
    path = Path(path)
    for level in [*reversed(path.parents), path]:
        if level.is_dir():
            continue
        try:
            os.mkdir(level, 0o700)
        except FileExistsError:
            if not level.is_dir():
                raise
    return path


_MODES = ("w", "wb", "a", "ab")   # write-only: the fd is opened O_WRONLY


def open_private(path: str | Path, mode: str = "wb", *, append: bool = False, encoding: str | None = None) -> IO:
    """Open a file ritma writes for its own records: a new file is created 0600, a link at ``path`` is never
    followed, and anything but a regular file with one link is refused with an OSError: ELOOP for a link, EINVAL for a non-file, EMLINK for a hard-linked file.

    O_NONBLOCK keeps a FIFO from blocking the open; it is cleared again before the file is used (a run's stream.jsonl
    becomes a child's stdout). An existing regular file keeps its mode."""
    # The arguments io.open would check are checked here, before the file is opened or truncated, so a bad one never
    # leaks the fd fdopen has not yet taken.
    if mode not in _MODES:
        raise ValueError(f"open_private: mode {mode!r} is not one of {', '.join(sorted(_MODES))}")
    if encoding is not None:
        if "b" in mode:
            raise ValueError("open_private: a binary mode takes no encoding")
        # io's own check, not codecs.lookup: that accepts a non-text codec (rot13, base64) which io.open then
        # refuses, after the file was truncated. LookupError, as io.open raises it.
        io.TextIOWrapper(io.BytesIO(), encoding=encoding)
    nonblock = getattr(os, "O_NONBLOCK", 0)   # POSIX-only flags are skipped where absent; the type check still runs
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow and os.path.islink(path):   # Windows: no O_NOFOLLOW, so look first
        raise OSError(errno.ELOOP, "a link is not followed")
    # No O_TRUNC here: a file is truncated only after it is known to be this file alone.
    flags = (os.O_WRONLY | os.O_CREAT | nofollow | nonblock | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_BINARY", 0)   # Windows: no CRT newline translation under the text layer
             | (os.O_APPEND if append else 0))
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        if info.st_nlink != 1:                  # a hard link would write through to its twin
            raise OSError(errno.EMLINK, "the file has another link")
        if not append:
            os.ftruncate(fd, 0)
        if nonblock:
            os.set_blocking(fd, True)
    except BaseException:
        os.close(fd)
        raise
    # Outside the try: once os.fdopen has the fd, a failure in it (a bad encoding) has already closed it, and a second
    # close would raise EBADF over the real error or close an fd another thread was just given.
    # The mode and encoding were checked before os.open, so fdopen cannot fail before it owns the fd.
    return os.fdopen(fd, mode, encoding=encoding)


def write_private(path: str | Path, text: str) -> None:
    """Write ``text`` (UTF-8) to a record file through open_private."""
    with open_private(path, "w", encoding="utf-8") as stream:
        stream.write(text)
