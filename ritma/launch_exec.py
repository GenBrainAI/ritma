"""The trusted launch status of a wrapped run.

Inside an OS layer, bench's anchor starts the wrapper, not the CLI, so the anchor cannot tell a CLI that never
started from one that started and failed. The last step of the wrapper reports it instead, on a pipe only it holds:
``S`` just before it execs the CLI, then ``E`` and the error if that exec fails, or ``R`` and a reason if the layer
refused first. The pipe is close-on-exec, so the CLI it starts never holds it and cannot write to it: what the CLI
prints or how it exits never decides whether it started.

``python -I -c '...main()' <fd> -- <cmd...>`` runs this step on its own (inside sandbox-exec on macOS); the Landlock
helper calls ``exec_reporting`` after it restricts itself.
"""
from __future__ import annotations

import os
import sys

STARTED, FAILED, REFUSED = b"S", b"E", b"R"
TEXT_MAX = 48  # what a report carries of an error text; bench reads at most bench.STATUS_MAX bytes


def report(fd: int | None, kind: bytes, text: str = "") -> None:
    if fd is None:
        return
    try:
        os.write(fd, kind + text.encode("utf-8", "replace")[:TEXT_MAX])
    except OSError:
        pass  # no report reads as "did not reach the CLI" only when nothing was written; never raise here


def exec_reporting(fd: int | None, cmd: list[str]) -> None:
    """Exec ``cmd``, reporting on ``fd`` that the exec was reached, and its error if it fails."""
    if fd is not None:
        os.set_inheritable(fd, False)  # closed by a successful exec: the CLI never holds the report pipe
        os.write(fd, STARTED)          # if this fails it raises, and nothing is exec'd
    try:
        os.execvp(cmd[0], cmd)
    except OSError as exc:
        report(fd, FAILED, exc.strerror or type(exc).__name__)
        sys.stderr.write(f"ritma launch: {cmd[0]}: {exc.strerror or type(exc).__name__}\n")
        raise SystemExit(127)


def main(argv=None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    try:
        fd = int(argv[0])
    except (IndexError, ValueError):
        sys.stderr.write("ritma launch: usage: <fd> -- <cmd...>\n")
        raise SystemExit(126)
    if len(argv) < 3 or argv[1] != "--":
        report(fd, REFUSED, "usage")
        sys.stderr.write("ritma launch: usage: <fd> -- <cmd...>\n")
        raise SystemExit(126)
    exec_reporting(fd, argv[2:])
