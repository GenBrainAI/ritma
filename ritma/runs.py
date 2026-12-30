"""The run store: one directory per run or refusal, and ``ritma runs``, its one reader.

The launcher writes through ``start``/``finish``,
or ``refuse`` before any third-party code starts. Each file is written under a temporary name and
renamed, so a crash leaves a ``started`` record, which reads as ``incomplete``. Environment variable
names are stored, never their values. The reader refuses a damaged file, naming it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

from ritma.private import private_dirs

HOME = "~/.ritma"
CONTRACT = 1  # `ritma_runs` in every JSON body the reader prints; APU checks it


class RunError(ValueError):
    """A read that failed: which file (None when the run itself is missing) and why."""

    def __init__(self, file: str | None, reason: str):
        super().__init__(f"{file}: {reason}" if file else reason)
        self.file, self.reason = file, reason
_RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")


def _dir(home: str | Path, run_id: str) -> Path:
    if not _RUN_ID.match(run_id):
        raise RunError(None, f"run {run_id!r}: not a run id")
    return Path(home).expanduser() / "runs" / run_id


def _write(path: Path, text: str) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _new(home, manifest: dict, status: str, **fields) -> tuple[str, Path]:
    run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(4)
    path = _dir(home, run_id)
    # Every level ritma creates is 0700; an existing home or runs/ keeps its mode (private_dirs).
    private_dirs(path.parent)
    path.mkdir(mode=0o700)
    body = json.dumps(manifest, sort_keys=True)
    record = {"run": run_id, "status": status, "manifest": manifest, "manifest_sha256": _sha(body),
              "started_at": int(time.time()), **fields}
    _write(path / "record.json", json.dumps(record, indent=2, sort_keys=True) + "\n")
    return run_id, path


def start(home, manifest: dict, *, argv: list[str], env_names: list[str]) -> str:
    return _new(home, manifest, "started", argv=list(argv), env_names=sorted(env_names))[0]


def refuse(home, manifest: dict, *, field: str, reason: str, expected: str | None = None) -> str:
    run_id, path = _new(home, manifest, "refused")
    _write(path / "refusal.json", json.dumps({"field": field, "reason": reason, "expected": expected}, sort_keys=True) + "\n")
    return run_id


SESSION_FORMAT = 4  # upstream's durable session log version at the pin; another version is not classified


def _kind(event: dict) -> str | None:
    reason = (event.get("data") or {}).get("reason") if isinstance(event.get("data"), dict) else None
    return reason.get("kind") if isinstance(reason, dict) and isinstance(reason.get("kind"), str) else None


def classify(exit_code: int, events: list[dict]) -> tuple[str, str | None]:
    """(status, end reason kind), from the last turn. Upstream may log events after a turn ends,
    so success is: exit 0, the last opened turn has its turn/end, and that end's kind is completed.
    No end event (a cut-off log, or a turn opened again) is incomplete, never success."""
    last_start = max((i for i, e in enumerate(events) if e.get("type") == "turn/start"), default=-1)
    ends = [(i, e) for i, e in enumerate(events) if e.get("type") == "turn/end"]
    closed = bool(ends) and ends[-1][0] > last_start
    reason = _kind(ends[-1][1]) if ends else None
    if exit_code != 0 or (closed and reason != "completed"):
        return "failed", reason
    if closed and reason == "completed":
        return "succeeded", reason
    return "incomplete", reason


def finish(home, run_id: str, *, exit_code: int, session: list[str], denials: list[str]) -> str:
    path = _dir(home, run_id)
    record = _load(path / "record.json")
    events = []
    for line in session:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):  # deep nesting is not an event either
            event = {"type": "unparsed"}
        events.append(event if isinstance(event, dict) else {"type": "unparsed"})
    text = "".join(line.rstrip("\n") + "\n" for line in session)
    _write(path / "session.jsonl", text)
    _write(path / "sandbox.log", "".join(d.rstrip("\n") + "\n" for d in denials))
    version = events[0].get("version") if events and events[0].get("type") == "session" else None
    status, reason = classify(exit_code, events)
    if version != SESSION_FORMAT and status == "succeeded":
        status = "incomplete"  # an unknown log format is never read as success
    record.update(status=status, session_format=version, exit_code=exit_code, end_reason=reason, session_sha256=_sha(text),
                  ended_at=int(time.time()))
    _write(path / "record.json", json.dumps(record, indent=2, sort_keys=True) + "\n")
    return status


def _load(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        # The kind only: an OSError's text carries the absolute path.
        raise RunError(path.name, f"cannot read: {type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise RunError(path.name, "not a record")
    return data


def read(home, run_id: str) -> dict:
    path = _dir(home, run_id)
    if not path.is_dir():
        raise RunError(None, f"run {run_id}: no such run")
    record = _load(path / "record.json")
    # An object without its run id and status is not a record: every reader indexes both.
    if not isinstance(record.get("run"), str) or not isinstance(record.get("status"), str):
        raise RunError("record.json", "not a record")
    if record.get("status") == "started":
        record["status"] = "incomplete"
    if record.get("status") == "refused":
        record["refusal"] = _load(path / "refusal.json")
    if "session_sha256" in record:
        try:
            text = (path / "session.jsonl").read_text(encoding="utf-8")
            denials = (path / "sandbox.log").read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            raise RunError(Path(getattr(exc, "filename", None) or "session.jsonl").name, "cannot read") from exc
        if _sha(text) != record["session_sha256"]:
            raise RunError("session.jsonl", "changed after the run finished")
        record["denials"] = denials
    return record


def error_body(run_id: str, exc: RunError) -> dict:
    return {"ritma_runs": CONTRACT, "run": run_id, "error": {"file": exc.file, "reason": exc.reason}}


def list_runs(home) -> list[dict]:
    """One row per run, oldest first: its status, or the error that kept it from being read."""
    root = Path(home).expanduser() / "runs"
    rows = []
    for path in sorted(root.iterdir()) if root.is_dir() else []:
        try:
            rows.append({"run": path.name, "status": read(home, path.name)["status"]})
        except RunError as exc:
            rows.append({k: v for k, v in error_body(path.name, exc).items() if k != "ritma_runs"})
    return rows
