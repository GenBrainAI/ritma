"""``ritma bench``: a real probe. Each manifest runs headless Claude Code on each task; an executable check judges.

The task file is the evaluator's input, not a manifest: it names a fixture directory, a prompt and a check
(an argv; exit 0 is a pass). Before any model call, each check must fail on the untouched fixture (its
known-negative); a task whose check passes there is refused. After the agent stops, the check runs on a pristine
copy of the fixture with only the agent's allowed edits carried over (``run_check``), in a minimal environment.

Each manifest is built for claude-code; its config becomes ``claude -p`` flags (``argv``). Each run gets a
fresh copy of the fixture, a kill timer from ``limits.max_seconds``, and its stream-json log, argv and final
workspace under the log directory, so a run can be inspected and replayed later. The ``claude`` binary is
injectable, so tests use a fake that prints recorded stream-json and never call a model.

Runs need POSIX process groups (``os.killpg``), so on Windows ``preflight`` refuses bench up front.
"""
from __future__ import annotations

import contextlib
import errno
import fnmatch
import hashlib
import importlib.util
import json
import math
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from ritma import replay
from ritma import fs_sandbox
from ritma.build import build
from ritma.private import open_private, private_dirs, write_private
from ritma.errors import ValidationError
from ritma.loader import load, read_limited
from ritma.runtimes import runtime

LOGS = ".ritma/bench"
VERSION = 1
CHECK_SECONDS = 120
MAX_SECONDS = 600  # the kill timer when a manifest declares no stop_rule.max_seconds
TASK_KEYS = {"id": True, "fixture": True, "prompt": True, "check": True, "protect": False, "check_seconds": False,
             "editable": True, "expect_tests": True}
# Carry is by allowlist: only a changed regular file matching the task's `editable` globs reaches the check. These
# lists are a second layer under it, matched case-folded (macOS paths are case-insensitive). Files that configure
# the test run rather than the code under test:
INFRA = frozenset({"conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "tox.ini", "setup.cfg",
                   "setup.py", "pyproject.toml", "noxfile.py", "sitecustomize.py", "usercustomize.py"})
# Files and directories a CLI reads from its workspace as instructions or settings.
STEERING = frozenset({".cursor", ".codex", ".claude", "agents.md", "agents.override.md", "claude.md", "claude.local.md",
                      ".cursorrules", ".cursorignore", ".mcp.json"})


WINDOWS = ("a run is stopped through its POSIX process group, which Windows does not have, so bench and "
           "`improve --probe bench` run on macOS and Linux only; nothing was run. validate, build, resolve and the "
           "fixture probe work on Windows")


def _os_name() -> str:
    return os.name


def preflight() -> None:
    """Refuse, before any check or model call, a host that cannot complete a run (ValueError, one line)."""
    if _os_name() == "nt":
        raise ValueError(WINDOWS)
    if importlib.util.find_spec("pytest") is None:
        raise ValueError(f"pytest is not installed for {sys.executable}, and every check is run as pytest by this "
                         "Python; nothing was run. Install the bench extra (`pip install 'ritma[bench]'` from "
                         "the source you installed ritma from) or pytest itself")


def _installed_modules() -> frozenset[str]:
    """Every top-level module the check's interpreter can import: a new top-level file or package of the same name
    would shadow it (pytest, its plugins and dependencies, pygments, the stdlib, ...)."""
    import pkgutil
    names = set(sys.stdlib_module_names) | {m.name for m in pkgutil.iter_modules()} | {"conftest"}
    return frozenset(n.casefold() for n in names)


SHADOWED = _installed_modules()
_ID = re.compile(r"^[a-z0-9][a-z0-9._\-]*$")
_IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc")


def check_tasks(data: Any, root: Path) -> tuple[list[dict], list[ValidationError]]:
    """(tasks, errors) for a parsed task file. Fixtures and protected files stay inside the task file's directory."""
    if not isinstance(data, dict) or set(data) != {"tasks"} or not isinstance(data["tasks"], list) or not data["tasks"]:
        return [], [ValidationError("tasks", "the task file must be a mapping with one key, tasks: a nonempty list")]
    errors: list[ValidationError] = []
    seen: set[str] = set()

    def inside(rel: Any, path: str, want_dir: bool) -> None:
        if not isinstance(rel, str) or not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
            errors.append(ValidationError(path, "must be a relative path inside the task file's directory"))
        elif not ((root / rel).is_dir() if want_dir else (root / rel).is_file()):
            errors.append(ValidationError(path, f"no such {'directory' if want_dir else 'file'}: {rel}"))

    for i, task in enumerate(data["tasks"]):
        at = f"tasks[{i}]"
        if not isinstance(task, dict):
            errors.append(ValidationError(at, "must be a mapping"))
            continue
        errors += [ValidationError(f"{at}.{k}", "unknown key") for k in task if k not in TASK_KEYS]
        errors += [ValidationError(f"{at}.{k}", "required") for k, need in TASK_KEYS.items() if need and k not in task]
        if "id" in task:
            if not isinstance(task["id"], str) or not _ID.match(task["id"]):
                errors.append(ValidationError(f"{at}.id", "must be a lower-case name (a-z, 0-9, '.', '_', '-')"))
            elif task["id"] in seen:
                errors.append(ValidationError(f"{at}.id", f"duplicate task id {task['id']}"))
            else:
                seen.add(task["id"])
        if "fixture" in task:
            inside(task["fixture"], f"{at}.fixture", True)
            fixture = root / task["fixture"] if isinstance(task["fixture"], str) else None
            links = sorted(str(p.relative_to(fixture)) for p in fixture.rglob("*") if p.is_symlink()) \
                if fixture is not None and fixture.is_dir() else []
            if links:  # a fixture is copied into every workspace; a link in it would point a run outside
                errors.append(ValidationError(f"{at}.fixture", f"holds a symlink ({', '.join(links)})"))
            steering = sorted(str(p.relative_to(fixture)) for p in fixture.rglob("*")
                              if p.name.casefold() in STEERING) if fixture is not None and fixture.is_dir() else []
            if steering:  # each CLI reads these as instructions or settings from its workspace
                errors.append(ValidationError(f"{at}.fixture", f"holds files that steer a CLI ({', '.join(steering)})"))
        if "prompt" in task and (not isinstance(task["prompt"], str) or not task["prompt"].strip()):
            errors.append(ValidationError(f"{at}.prompt", "must be a nonempty string"))
        check = task.get("check")
        if "check" in task and (not isinstance(check, list) or not check or not all(isinstance(a, str) and a for a in check)):
            errors.append(ValidationError(f"{at}.check", "must be a nonempty list of strings (an argv, not a shell line)"))
        if "protect" in task:
            if not isinstance(task["protect"], list):
                errors.append(ValidationError(f"{at}.protect", "must be a list of files in the fixture"))
            elif isinstance(task.get("fixture"), str):
                for j, rel in enumerate(task["protect"]):
                    inside(f"{task['fixture']}/{rel}" if isinstance(rel, str) and rel else rel, f"{at}.protect[{j}]", False)
        if "editable" in task and (not isinstance(task["editable"], list) or not task["editable"]
                                   or not all(isinstance(g, str) and g and not g.startswith("/") for g in task["editable"])):
            errors.append(ValidationError(f"{at}.editable", "must be a nonempty list of relative glob patterns "
                                                            "(the only files a run's edits are carried from)"))
        if "expect_tests" in task and (not isinstance(task["expect_tests"], list) or not task["expect_tests"]
                                       or not all(isinstance(t, str) and "::" in t for t in task["expect_tests"])):
            errors.append(ValidationError(f"{at}.expect_tests", "must be a nonempty list of test ids (module::name), "
                                                                "every one of which must pass"))
        seconds = task.get("check_seconds")
        if "check_seconds" in task and (not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 1):
            errors.append(ValidationError(f"{at}.check_seconds", "must be an integer of at least 1"))
    return (data["tasks"] if not errors else []), errors


def argv(config: dict, prompt: str, claude: str = "claude") -> list[str]:
    """The ``claude -p`` command for a claude-code run config. Data in, a list of strings out; nothing runs."""
    limits = config.get("limits") or {}
    cmd = [claude, "-p", "--output-format", "stream-json", "--verbose",
           "--model", config["model"], "--system-prompt", config["system_prompt"],
           "--tools", ",".join(config["tools"]),
           # Only the manifest's servers: not the host's plugins or MCP servers.
           # No settings source at all: the host's user settings, and the work dir's .claude files,
           # which the agent can write, never steer the run. Real CLI 2.1.321: "" loads none of user/project/local.
           "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
           "--permission-prompts", "none"]
    if config.get("allowed_tools"):
        cmd += ["--allowedTools", ",".join(config["allowed_tools"])]
    if config.get("disallowed_tools"):
        cmd += ["--disallowedTools", ",".join(config["disallowed_tools"])]
    if config.get("mcp_servers"):
        cmd += ["--mcp-config", json.dumps({"mcpServers": config["mcp_servers"]}, sort_keys=True)]
    if "max_turns" in limits:
        cmd += ["--max-turns", str(limits["max_turns"])]
    if "max_budget_usd" in limits:
        cmd += ["--max-budget-usd", str(limits["max_budget_usd"])]
    if config.get("effort"):
        cmd += ["--effort", config["effort"]]
    if config.get("permission_mode"):
        cmd += ["--permission-mode", config["permission_mode"]]
    if config.get("agents"):
        cmd += ["--agents", json.dumps(config["agents"], sort_keys=True)]
    return cmd + ["--", prompt]  # last, after --: a prompt starting with "-" is never a flag


# What every CLI run may see of the host: where it runs, who and where home is, locale, terminal, proxies and CA
# bundles. Nothing else passes but the CLI's own login variables: no AWS_*, GITHUB_TOKEN, other keys.
AGENT_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "TZ",
             "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "__CF_USER_TEXT_ENCODING",
             "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
             "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")


def agent_env(rt=None) -> dict[str, str]:
    """A CLI run's environment, from an allowlist: AGENT_ENV plus the runtime's login variables. The running Python's
    bin comes first on PATH, so the agent's own test runs find its pytest."""
    login = rt.login_env if rt is not None else ()
    # RITMA_PASS_ENV: name globs the operator passes through on purpose (the tests' fake CLIs read FAKE_*).
    passed = [g for g in os.environ.get("RITMA_PASS_ENV", "").split(",") if g.strip()]
    env = {k: v for k, v in os.environ.items()
           if k in AGENT_ENV or k in login or any(fnmatch.fnmatchcase(k, g.strip()) for g in passed)}
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env.get("PATH", "")])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def child_env() -> dict[str, str]:
    """A claude-code run's environment (``agent_env``); kept for callers that start ``claude`` directly."""
    from ritma.runtimes import runtime
    return agent_env(runtime("claude-code"))


def _ignore(directory: str, names: list[str]) -> set[str]:
    """Caches, and every special file (a FIFO, a socket, a device): copying one would block or fail."""
    skip = set(_IGNORE(directory, names))
    for name in names:
        mode = os.lstat(os.path.join(directory, name)).st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            skip.add(name)
    return skip


def _copy(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=_ignore, symlinks=True)


def _keep(src: Path, dst: Path) -> list[str]:
    """Copy a run's final workspace into its evidence. A file or dir the agent made unreadable is left out and named
    (relative path only), never raised: one agent must not abort the bench.

    A leftover process of the run may still swap any folder of the workspace, or of the copy, for a link while this
    runs. So the workspace is read and the copy is
    written only relative to folder fds (_Cursor): every folder opened no-follow and checked to be the one listed,
    every file opened no-follow and checked to be the regular file listed, every new entry created with no-follow,
    and the modes set on the fds. What fails a check is not kept, and is named."""
    try:
        src_fd = os.open(src, _DIR_FLAGS)
    except OSError:
        return ["."]    # the root itself is unreadable (`chmod 000 .`) or not a real folder
    dst_fd = None
    try:
        top = os.fstat(src_fd)
        os.mkdir(dst, 0o700)
        dst_fd = os.open(dst, _DIR_FLAGS)
    except OSError:
        os.close(src_fd)
        if dst_fd is not None:
            os.close(dst_fd)
        return ["."]
    unkept: list[str] = []
    reader, writer = _Cursor(src_fd), _Cursor(dst_fd)
    folders = [((), top)]     # each folder copied, top-down; its mode and times are set deepest first, at the end
    dropped: set[tuple] = set()   # folders named as not kept: their copy is removed, never chmodded
    try:
        pending = [((), top)]
        while pending:
            parts, expect = pending.pop()
            here = "/".join(parts) or "."
            fd = reader.at(parts)
            out = writer.at(parts) if fd is not None and _same(fd, expect) else None
            listing = _scan(fd) if out is not None else None
            if listing is None:
                unkept.append(here)
                if parts:   # its copy was made before the source was checked, so take the empty copy out
                    dropped.add(parts)
                    parent = writer.at(parts[:-1])
                    try:
                        if parent is None:
                            raise OSError
                        os.rmdir(parts[-1], dir_fd=parent)
                    except OSError:
                        pass    # not removable by name (e.g. swapped): it keeps 0o700 below, and is still named
                continue
            for name, entry in listing:
                rel = "/".join(parts + (name,))
                mode = entry.st_mode
                if stat.S_ISDIR(mode):
                    if name in ("__pycache__", ".pytest_cache"):
                        continue
                    try:
                        os.mkdir(name, 0o700, dir_fd=out)
                    except OSError:
                        unkept.append(rel)
                        continue
                    pending.append((parts + (name,), entry))
                    folders.append((parts + (name,), entry))
                elif stat.S_ISLNK(mode):
                    try:   # kept as the link it is (copytree symlinks=True), never followed
                        os.symlink(os.readlink(name, dir_fd=fd), name, dir_fd=out)
                    except OSError:
                        unkept.append(rel)
                elif stat.S_ISREG(mode):
                    if not name.endswith(".pyc") and not _copy_file_at(fd, name, entry, out):
                        unkept.append(rel)
                # a FIFO, a socket or a device is skipped, as _ignore does
        for parts, entry in reversed(folders):
            if parts in dropped:
                continue
            fd = writer.at(parts)
            try:
                if fd is None:
                    raise OSError
                os.fchmod(fd, stat.S_IMODE(entry.st_mode))
                os.utime(fd, ns=(entry.st_atime_ns, entry.st_mtime_ns))
            except OSError:
                pass    # the copy keeps 0o700: _locked_folders and a later clean-up can still remove it
    finally:
        reader.close()
        writer.close()
        os.close(src_fd)
        os.close(dst_fd)
    return sorted(set(unkept))


def check_env(home: Path) -> dict[str, str]:
    """The check's whole environment: a PATH that finds the running Python's pytest, a locale, a fresh HOME and
    TMPDIR. No variable of the host comes through, so no secret does."""
    home.mkdir(parents=True, exist_ok=True)
    (home / "tmp").mkdir(exist_ok=True)
    return {"PATH": os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin", "/bin"]),
            "LANG": "en_US.UTF-8", "HOME": str(home), "TMPDIR": str(home / "tmp"),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}


def glob_match(path: str, pattern: str) -> bool:
    """Path-segment glob, case-folded: `*` and `?` never cross `/`; a `**` segment matches zero or more segments."""
    parts, pats = path.casefold().split("/"), pattern.casefold().strip("/").split("/")

    def go(i: int, j: int) -> bool:
        if j == len(pats):
            return i == len(parts)
        if pats[j] == "**":
            return any(go(k, j + 1) for k in range(i, len(parts) + 1))
        return i < len(parts) and fnmatch.fnmatchcase(parts[i], pats[j]) and go(i + 1, j + 1)

    return go(0, 0)


def _is_test_file(rel: str) -> bool:
    parts = rel.casefold().split("/")
    return any(p in ("tests", "test") for p in parts[:-1]) or parts[-1].startswith("test_") or parts[-1].endswith("_test.py")


def _refusal(task: dict, rel: str, fixture_top: set[str]) -> str | None:
    """Why a changed file is not carried into the check, or None. Allowlist first, then the case-folded layer."""
    folded = rel.casefold()
    parts = folded.split("/")
    if folded in {p.casefold() for p in task.get("protect", [])}:
        return "protected"
    if any(p in INFRA or p.endswith(".pth") for p in parts):
        return "test infrastructure"
    if any(p in STEERING for p in parts):
        return "steers a CLI"
    if _is_test_file(rel):
        return "a test file"
    if not any(glob_match(rel, g) for g in task["editable"]):
        return "not editable in this task"
    top = parts[0][:-3] if len(parts) == 1 and parts[0].endswith(".py") else parts[0]
    if parts[0] not in fixture_top and top in SHADOWED:
        return "shadows an installed module"
    return None


def _remove_tree(top: Path) -> None:
    """Empty ``top`` without recursion, opening each folder first. Every folder
    below ``top`` is reached, and every entry unlinked or removed, relative to its parent's fd, so a folder swapped
    for a link mid-walk is never followed and nothing outside is deleted; what cannot
    be removed is left to the caller's own cleanup."""
    top_fd, _changed = _open_folders(top)
    if top_fd is None:
        return
    cursor = _Cursor(top_fd)
    try:
        order, pending = [], [()]
        while pending:
            parts = pending.pop()
            fd = cursor.at(parts)
            if fd is None:
                continue
            order.append(parts)
            for name, entry in _listing(fd):
                if stat.S_ISDIR(entry.st_mode):
                    pending.append(parts + (name,))
                    continue
                try:
                    os.unlink(name, dir_fd=fd)
                except OSError:
                    pass
        for parts in reversed(order[1:]):
            parent = cursor.at(parts[:-1])
            if parent is None:
                continue
            try:
                os.rmdir(parts[-1], dir_fd=parent)
            except OSError:
                pass
    finally:
        cursor.close()
        os.close(top_fd)


DISCARD_SECONDS = 5.0


def _discard(top: Path, left: list | None = None) -> None:
    """Remove one of bench's temp dirs on every exit path, never raising. _remove_tree, then the dir itself, again with a short backoff while
    entries keep coming back; a dir still there after DISCARD_SECONDS is named on stderr with the last error (its
    name and the error's code only), and appended to ``left`` for the task row, marked unscrubbed."""
    deadline, delay = time.monotonic() + DISCARD_SECONDS, 0.01
    while True:
        try:
            _remove_tree(top)
            os.rmdir(top)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            error = errno.errorcode.get(exc.errno, "error") if exc.errno else "error"
        if time.monotonic() >= deadline:
            why = "a process of the run still writes in it" if error == "ENOTEMPTY" else "it is left in place"
            print(f"bench: could not remove {top} ({error}): {why}, unscrubbed", file=sys.stderr)
            if left is not None:
                left.append({"path": str(top), "error": error, "scrubbed": False})
            return
        time.sleep(delay)
        delay = min(delay * 2, 0.2)


def _temp_dir(stack: contextlib.ExitStack, prefix: str, left: list | None = None) -> Path:
    """A new private temp dir, removed by _discard when ``stack`` closes (on a return, an error or an interrupt);
    one it cannot remove goes to ``left``."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    stack.callback(_discard, path, left)
    return path


def _mkdirs(path: Path) -> None:
    """mkdir -p without recursion (Path.mkdir(parents=True) and os.makedirs recurse)."""
    for folder in [*reversed(path.parents), path]:
        if not folder.is_dir():
            folder.mkdir(exist_ok=True)


def _carry(task: dict, workspace: Path, fixture: Path, check_dir: Path) -> tuple[list[dict], list[str]]:
    """Copy into ``check_dir`` (a pristine copy of the fixture) each changed regular file the task allows.

    Returns (refused changes, missing protected files). A symlink, file or directory, or a special file (a FIFO) is
    refused and never followed or opened; nothing is ever written into the agent's workspace."""
    # The same exclusions as ``_copy``: a cache was never copied into the check directory or the workspace, so it
    # is neither a file the agent deleted nor one to remove.
    fixture_files = {str(p.relative_to(fixture)) for p in fixture.rglob("*") if p.is_file()
                     and not p.name.endswith(".pyc")
                     and not {"__pycache__", ".pytest_cache"} & set(p.relative_to(fixture).parts)}
    fixture_top = {p.name.casefold() for p in fixture.iterdir()}
    refused, seen = [], set()
    # The work dir is read only relative to folder fds (_Cursor), every folder opened no-follow and checked to be the
    # one listed, every file opened no-follow and checked to be the regular file listed: a folder swapped for a link
    # to ~/.ssh mid-walk is never entered. A folder that cannot be opened or listed is
    # passed over, as os.walk does.
    try:
        top_fd = os.open(workspace, _DIR_FLAGS)
    except OSError:
        top_fd = None
    cursor = _Cursor(top_fd) if top_fd is not None else None
    try:
        pending = [((), os.fstat(top_fd))] if top_fd is not None else []
        while pending:
            parts, expect = pending.pop()
            fd = cursor.at(parts)
            if fd is None or not _same(fd, expect):
                continue
            for name, entry in _scan(fd) or []:
                rel = "/".join(parts + (name,))
                if stat.S_ISLNK(entry.st_mode):
                    refused.append({"path": rel, "reason": "a symlink"})
                    continue
                if stat.S_ISDIR(entry.st_mode):
                    if name not in ("__pycache__", ".pytest_cache"):
                        pending.append((parts + (name,), entry))
                    continue
                if not stat.S_ISREG(entry.st_mode):
                    refused.append({"path": rel, "reason": "not a regular file"})
                    continue
                seen.add(rel.casefold())
                if name.endswith(".pyc"):
                    continue
                data = _read_at(fd, name, entry)
                if data is None:
                    refused.append({"path": rel, "reason": "unreadable"})   # never carried, never aborts
                    continue
                if rel in fixture_files and (fixture / rel).read_bytes() == data:
                    continue
                why = _refusal(task, rel, fixture_top)
                if why:
                    refused.append({"path": rel, "reason": why})
                    continue
                dest = check_dir / rel
                _mkdirs(dest.parent)
                dest.write_bytes(data)
    finally:
        if cursor is not None:
            cursor.close()
            os.close(top_fd)
    protected = {p.casefold() for p in task.get("protect", [])}
    missing = sorted(rel for rel in fixture_files if rel.casefold() in protected and rel.casefold() not in seen)
    for rel in sorted(fixture_files):
        if rel.casefold() in seen or rel.casefold() in protected:
            continue
        why = _refusal(task, rel, fixture_top)
        if why:
            refused.append({"path": rel, "reason": f"{why} (deleted)"})
        else:
            (check_dir / rel).unlink(missing_ok=True)
    return sorted(refused, key=lambda r: r["path"]), missing


MAX_REPORT_BYTES = 5 * 1024 * 1024


def read_report(path: Path) -> dict[str, bool] | None:
    """{test id: passed} from a JUnit XML report (``classname::name``), or None when there is no readable report."""
    import xml.etree.ElementTree as ET
    try:
        if not path.is_file() or path.stat().st_size > MAX_REPORT_BYTES:
            return None
        root = ET.fromstring(path.read_bytes())
    except (OSError, ET.ParseError):
        return None
    out: dict[str, bool] = {}
    for case in root.iter("testcase"):
        tid = f"{case.get('classname', '')}::{case.get('name', '')}"
        out[tid] = out.get(tid, True) and not any(child.tag in ("failure", "error", "skipped") for child in case)
    return out


def judge(task: dict, report: dict[str, bool] | None) -> dict:
    """The verdict from the parsed report: the report exists, holds exactly ``expect_tests`` and each passed."""
    expected = set(task["expect_tests"])
    if report is None:
        return {"passed": False, "why": "no report", "missing": sorted(expected), "extra": [], "failed": []}
    missing, extra = sorted(expected - set(report)), sorted(set(report) - expected)
    failed = sorted(t for t in expected & set(report) if not report[t])
    ok = not missing and not extra and not failed
    return {"passed": ok, "why": None if ok else "report differs", "missing": missing, "extra": extra, "failed": failed}


def run_check(task: dict, workspace: Path, fixture: Path, env: dict[str, str] | None = None, *,
              layer: str | None = None, deny=(), left: list | None = None) -> dict:
    """Judge only the agent's allowed edits: a pristine copy of the fixture with the allowed changed files carried
    over, the check run there in ``check_env`` with a JUnit report written outside it, and the verdict read from
    that report. ``env`` is accepted for callers and ignored: the check never gets the host's variables.
    ``left`` collects a temp dir of the check that could not be removed.

    The check imports the edited files, so it runs the agent's code: it runs under the bench's
    anchor in a process group of its own, reaped like the run before this returns, and inside ``layer`` (the run's
    OS layer) when one is given, writing only to its check dir and its own temp dir, ``deny`` out of reach.
    The reap ends the check's group only: a writer the edited code starts with setsid or a double fork leaves the
    group and can outlive it. It gains no reach (under a layer it stays confined; with no layer a
    restricting fs is refused); ending it too would need a PID namespace or a subreaper."""
    with contextlib.ExitStack() as stack:
        tmp = _temp_dir(stack, "ritma-check-", left)   # the check's survivor may still write: _discard
        check_dir, own = Path(tmp) / "ws", Path(tmp) / "own"   # own: the check's HOME, TMPDIR and report
        report_path = own / "report" / "junit.xml"
        _copy(fixture, check_dir)
        refused, missing = _carry(task, Path(workspace), Path(fixture), check_dir)
        base = {"refused": refused}
        if missing:  # a protected file deleted or renamed: the run fails, whatever the check would say
            return {**base, "exit": None, "passed": False, "output": f"protected files missing: {', '.join(missing)}",
                    "report": {"passed": False, "why": "protected file missing", "missing": missing, "extra": [], "failed": []}}
        child_env = check_env(own / "home")
        report_path.parent.mkdir()
        argv = list(task["check"]) + [f"--junitxml={report_path}", "-o", "junit_family=xunit2"]
        if layer is not None:
            state = Path(tmp) / "layer"
            state.mkdir(mode=0o700)
            try:
                argv = fs_sandbox.wrap_check(argv, layer, ws=check_dir, tmp=own, state=state, deny=deny,
                                             runtime=shutil.which(argv[0], path=child_env["PATH"]) or argv[0])
            except fs_sandbox.LayerRefused as exc:
                return {**base, "exit": None, "passed": False, "output": f"check not started: {exc}",
                        "report": judge(task, None)}
        exit_code, output = _check_group(argv, check_dir, child_env, Path(tmp) / "logs",
                                         task.get("check_seconds", CHECK_SECONDS), layer)
        verdict = judge(task, read_report(report_path) if exit_code is not None or report_path.exists() else None)
        return {**base, "exit": exit_code, "passed": verdict["passed"], "output": output, "report": verdict}


def _check_group(argv: list[str], cwd: Path, env: dict[str, str], logs: Path, seconds: float,
                 layer: str | None) -> tuple[int | None, str]:
    """Run the check as the run is run: under the anchor, in a new session, its whole group SIGKILLed and reaped
    once it reports or times out, so nothing left in its group writes afterwards; a process that left the group
    (setsid, a double fork) is not reached. (exit code or None, the output's tail)."""
    logs.mkdir()
    with open(logs / "stream.jsonl", "wb") as out, open(logs / "stderr.txt", "wb") as err:
        try:
            proc, status_r, alive_w = _start(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        except OSError as exc:
            return None, f"check did not start: {exc.strerror}"
        try:
            report = _await_status(status_r, seconds)
            timed_out = report is None
            reaped = _reap_group(proc)
            if timed_out:
                report = _await_status(status_r, GRACE_SECONDS) or b""
        except BaseException:
            if proc.returncode is None:   # as in _run_task: SIGKILL the pinned group first, then reap
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                _reap_group(proc)
            raise
        finally:
            os.close(status_r)
            os.close(alive_w)
    output = ((logs / "stream.jsonl").read_bytes()[-4000:] + (logs / "stderr.txt").read_bytes()[-4000:]).decode(
        errors="replace")[-2000:]
    code, start_error = _status(report)
    if not reaped:
        return None, "the check's group did not end"
    if timed_out:
        return None, "check timed out"
    if start_error is not None:
        return None, f"check did not start: {start_error}"
    if code is None:
        return None, "the check reported no status"
    if layer is not None and _layer_refused(layer, code, logs):
        return None, f"check not started: the OS layer ({layer}) refused it: {output.strip()[:300]}"
    return code, output


def known_negative(task: dict, root: Path, env: dict[str, str]) -> str | None:
    """None when the check fails on the untouched fixture; otherwise why the task is refused."""
    fixture = root / task["fixture"]
    with contextlib.ExitStack() as stack:
        tmp = _temp_dir(stack, "ritma-kn-")
        ws = Path(tmp) / "ws"
        _copy(fixture, ws)
        result = run_check(task, ws, fixture, env)
    if result["passed"]:
        return "check passes on the untouched fixture, so it cannot tell a fix from none"
    if result["report"]["why"] == "no report":
        return f"check wrote no test report on the untouched fixture: {result['output']}"
    return None


# The run's group leader is this anchor, not the agent: a small Python the bench starts in a new session. It runs the
# agent as its child (same group, same cwd, env and stdio), reports the agent's exit status on a pipe, then waits to
# be killed. The bench reaps it only after its last group signal, so the group id (the anchor's pid) cannot be reused
# by another process while the bench may still signal it (cycle 5 Mac 6b). It is portable: no os.waitid, which
# macOS Python only has from 3.13. The anchor outlives SIGTERM (a handler, which exec resets for the agent) so a
# timed-out agent's status is still reported; SIGKILL ends it. -I: nothing in the agent's workspace is importable.
# It also exits on EOF of a second pipe whose write end only the bench holds, closed after the reap: a bench that dies
# (even by SIGKILL) never leaves the anchor paused for ever.
_ANCHOR = """
import os, signal, subprocess, sys, threading
signal.signal(signal.SIGTERM, lambda *_: None)
status, alive = int(sys.argv[1]), int(sys.argv[2])


def watch():
    while os.read(alive, 1):
        pass
    os._exit(0)


threading.Thread(target=watch, daemon=True).start()
carry = tuple(int(fd) for fd in sys.argv[3].split(",") if fd)
try:
    child = subprocess.Popen(sys.argv[4:], pass_fds=carry)
except OSError as exc:
    report = "E" + (exc.strerror or type(exc).__name__)
else:
    report = None
for fd in carry:
    os.close(fd)
if report is None:
    report = str(child.wait())
os.write(status, report.encode())
os.close(status)
while True:
    signal.pause()
"""
GRACE_SECONDS = 5
STATUS_MAX = 64  # a status report is an exit code or "E" and an error text; anything longer is not one


def _start(cmd: list[str], *, carry: tuple[int, ...] = (), **popen: Any) -> tuple[subprocess.Popen, int, int]:
    """Start the anchor (the group leader) running ``cmd``. Return it, the read end of its status pipe, and the write
    end of its alive pipe, which the caller closes only after the anchor is reaped. Each fd in ``carry`` is handed
    on to ``cmd`` and closed in the anchor."""
    status_r, status_w = os.pipe()
    alive_r, alive_w = os.pipe()
    try:
        proc = subprocess.Popen([sys.executable, "-I", "-c", _ANCHOR, str(status_w), str(alive_r),
                                 ",".join(map(str, carry)), *cmd],
                                pass_fds=(status_w, alive_r, *carry), start_new_session=True, **popen)
    except BaseException:
        os.close(status_r)
        os.close(alive_w)
        raise
    finally:
        os.close(status_w)
        os.close(alive_r)
    return proc, status_r, alive_w


def _await_status(status_r: int, seconds: float | None) -> bytes | None:
    """The anchor's report once it closes the pipe; None if ``seconds`` pass first (the agent is still running).
    It reads at most STATUS_MAX + 1 bytes: a longer report is cut there and parses as no status."""
    import select
    data, deadline = b"", None if seconds is None else time.monotonic() + seconds
    while True:
        wait = None if deadline is None else deadline - time.monotonic()
        if wait is not None and wait <= 0:
            return None
        if select.select([status_r], [], [], wait)[0]:
            part = os.read(status_r, STATUS_MAX + 1 - len(data))
            if not part:
                return data
            data += part
            if len(data) > STATUS_MAX:
                return data


def _others_alive(pgid: int) -> bool:
    """Is any live process other than the leader in the group? Used only to end the TERM grace early: safety does
    not depend on it, since SIGKILL is always sent while the leader pins the group. Unknown counts as alive."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "pgid=", "-o", "stat="], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    for line in out.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[1] == str(pgid) and fields[0] != str(pgid) and not fields[2].startswith("Z"):
            return True
    return False


def _status(report: bytes) -> tuple[int | None, str | None]:
    """(exit code, start error) from the anchor's report: ``-?[0-9]{1,10}`` or ``E`` and a text; (None, None) otherwise."""
    if len(report) > STATUS_MAX:
        return None, None
    text = report.decode(errors="replace")
    if re.fullmatch(r"-?[0-9]{1,10}", text):
        return int(text), None
    if text.startswith("E"):
        return None, text[1:]
    return None, None


def _reap_group(proc: subprocess.Popen) -> bool:
    """After every run: kill whatever is left of the run's process group (a background writer the agent
    left behind) and wait until none of it is alive, so nothing can touch the workspace once the check starts.

    ``proc`` is the anchor, not yet reaped: both signals go to a group whose id it pins. It is reaped after the last
    signal; only then is the group probed with signal 0, which sends nothing, so a reused id costs a wait, never a kill.
    A second call, after the reap, signals nothing. The wait is bounded: False, with a line on stderr, if the anchor
    did not exit.
    """
    if proc.returncode is not None:
        return True  # already reaped: its id may belong to someone else now
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break  # cannot happen while the anchor is unreaped; never retry with another id
        except PermissionError:
            continue  # macOS refuses a group of zombies only; still send SIGKILL, it costs nothing
        if sig == signal.SIGTERM:
            deadline = time.monotonic() + GRACE_SECONDS
            while time.monotonic() < deadline and _others_alive(proc.pid):
                time.sleep(0.05)
    try:
        proc.wait(timeout=GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        print(f"bench: the run's group leader {proc.pid} did not exit {GRACE_SECONDS}s after SIGKILL; "
              "it is left unreaped", file=sys.stderr)
        return False
    deadline = time.monotonic() + GRACE_SECONDS
    while time.monotonic() < deadline:
        try:
            os.killpg(proc.pid, 0)
        except (ProcessLookupError, PermissionError):
            return True
        time.sleep(0.05)
    return True


TOKENS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
# modelUsage's camelCase keys, per model, for the same four counts.
_MODEL_TOKENS = dict(zip(("inputTokens", "outputTokens", "cacheCreationInputTokens", "cacheReadInputTokens"), TOKENS))


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def usd_cost(value: Any) -> bool:
    """A reported cost that can be charged: a finite number >= 0. json.loads accepts NaN, Infinity and negatives,
    and one NaN charge makes the total NaN, which no `spent > cap` comparison can trip again."""
    return _number(value) and math.isfinite(value) and value >= 0


def usd_cap(value: Any) -> bool:
    """A total spend cap: a finite number above 0, as the CLI's usd_limit and schema._amount require."""
    return _number(value) and math.isfinite(value) and value > 0


def accounting(log: Path) -> dict:
    """Turns, cost and tokens over every result event of a run's stream-json log.

    A run with background agents emits one result event per main-loop segment, all at the end (Claude Code
    2.1.318). ``num_turns`` and ``usage`` are per segment, so they are summed (``usage`` is the main thread
    only); ``total_cost_usd`` and ``modelUsage`` are the session's running totals, subagents included, so
    the cost is the largest and ``session_tokens`` the last. No result event (a killed run): cost is None.
    """
    events = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            events.append(event)
    reported = [e["total_cost_usd"] for e in events if "total_cost_usd" in e]
    # A cost that is not a finite number >= 0 makes the run's cost unknown (None), so it is charged its budget.
    costs = reported if all(usd_cost(c) for c in reported) else []
    turns = [e["num_turns"] for e in events if _number(e.get("num_turns"))]
    tokens: dict[str, int] = {}
    for event in events:
        for key, value in (event.get("usage") or {}).items():
            if key in TOKENS and _number(value):
                tokens[key] = tokens.get(key, 0) + value
    session: dict[str, int] = {}
    models = next((e["modelUsage"] for e in reversed(events) if isinstance(e.get("modelUsage"), dict)), {})
    for usage in models.values():
        for key, value in (usage.items() if isinstance(usage, dict) else ()):
            if key in _MODEL_TOKENS and _number(value):
                session[_MODEL_TOKENS[key]] = session.get(_MODEL_TOKENS[key], 0) + value
    last = events[-1] if events else {}
    return {"result_events": len(events), "result_subtype": last.get("subtype"),
            "is_error": any(e.get("is_error") is True for e in events) if events else None,
            "turns": sum(turns) if turns else None, "cost_usd": max(costs) if costs else None,
            "tokens": tokens, "session_tokens": session}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_task(config: dict, task: dict, root: Path, out: Path, claude: str, env: dict[str, str]) -> dict:
    """One headless run and its check. Everything it leaves is under ``out``, with every login value the run was
    given scrubbed from it: the agent can print its environment into the stream, its
    stderr or a workspace file, and none of that may keep the token."""
    secrets_ = _run_secrets(runtime(config["target"]))
    left: list[dict] = []                       # temp dirs _discard could not remove
    try:
        row = _run_task(config, task, root, out, claude, env, left)
    finally:
        unrestored: list[str] = []
        changed = _scrub(out, secrets_, unrestored=unrestored)   # on every exit path, an error too
    locked = _locked_folders(out)
    if locked:
        row["out_locked"] = locked              # rm -rf fails on these
    if unrestored:
        row["out_unrestored"] = unrestored      # its mode could not be put back
    if left:
        row["temp_left"] = left                 # a temp dir _discard could not remove; the scrub covers out/ only
    if not secrets_:
        return row
    if changed and (out / "replay.json").is_file():
        # replay.json digests the stream as it was; the scrub rewrote it, so record it again from what is kept.
        try:
            write_private(out / "replay.json", json.dumps(replay.record(out), indent=2) + "\n")
        except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            (out / "replay.json").unlink(missing_ok=True)
            row["replay_error"] = str(exc)
    text = json.dumps(row)
    for name, value in secrets_.items():
        text = text.replace(json.dumps(value)[1:-1], f"[redacted {name}]")
    row = json.loads(text)
    if row.get("log") and row.get("log_sha256") and Path(row["log"]).is_file():
        row["log_sha256"] = _sha(Path(row["log"]))
    return row


def _launch_report(data: bytes) -> tuple[str, str | None]:
    """What the wrapper's last step reported on its launch pipe (ritma.launch_exec): ("started", None) when it reached
    the CLI's exec and the exec replaced it; ("not-started", error) when that exec failed; ("refused", why) when the
    layer refused, or nothing was written, so the CLI was never exec'd; ("unknown", None) for anything else, which
    is charged as a run. Only the wrapper holds the pipe, never the CLI, so nothing the CLI does decides this."""
    if len(data) > STATUS_MAX:
        return "unknown", None
    text = data.decode(errors="replace")
    if text == "S":
        return "started", None
    if text.startswith("SE"):
        return "not-started", text[2:]
    if text == "" or text.startswith("R"):
        return "refused", text[1:] or None
    return "unknown", None


def _layer_refused(layer: str, code, out: Path) -> bool:
    """Whether the OS layer refused before the CLI started: the Landlock helper exits 126 with its own line, and
    sandbox-exec names itself on stderr; either way the CLI wrote no event."""
    try:
        if (out / "stream.jsonl").stat().st_size:
            return False
        with open(out / "stderr.txt", "rb") as err:
            first = err.read(200)
    except OSError:
        return False
    if layer == "landlock":
        return code == 126 and first.startswith(b"ritma layer 2:")
    if layer == "seatbelt":
        return code not in (0, None) and first.startswith(b"sandbox-exec:")
    return False


def _scrub(out: Path, secrets_: dict[str, str], chunk: int = 1 << 20, unrestored: list | None = None) -> bool:
    """Replace every login value in the files under ``out`` by its name, reading each file in bounded chunks (a run
    can leave a large file) and keeping a value that straddles two chunks whole. A file it cannot read or rewrite is
    removed, since it might hold one; nothing here raises, so the caller's own error is the one reported. Returns
    whether any file changed."""
    if not secrets_ or not out.exists():
        return False
    pairs = [(value.encode(), f"[redacted {name}]".encode()) for name, value in secrets_.items()]
    keep = max(len(v) for v, _ in pairs) - 1
    # The run may have left a folder read-only, or with no read or search bit at all: the staged copy and the replace
    # need the owner's rwx on every folder, so each is opened before it is listed and every mode it had is restored
    # once the scrub ends, on any exit path. Every folder below out/ is reached, chmodded and
    # rewritten relative to its parent's fd, never by path, so a folder swapped for a link mid-walk is never followed.
    top_fd, opened = _open_folders(out)
    try:
        changed = _scrub_files(top_fd, pairs, keep, chunk) if top_fd is not None else False
    finally:
        failed = _restore_folders(out, top_fd, opened)
        if unrestored is not None:
            unrestored.extend(failed)
    return changed


def _chmod_folder(folder: Path, mode: int) -> bool:
    """chmod a folder without following a link. Where follow_symlinks=False is not implemented (some Linux libcs),
    a plain chmod, only after lstat shows a real folder. The swap that a plain chmod could follow
    cannot happen here: out/ is outside every path the run could write, and nothing of the run is left to write it.
    False when it could not be changed."""
    try:
        os.chmod(folder, mode, follow_symlinks=False)
        return True
    except NotImplementedError:
        pass
    except OSError:
        return False
    try:
        if stat.S_ISDIR(os.lstat(folder).st_mode):
            os.chmod(folder, mode)
            return True
    except OSError:
        pass
    return False


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def _open_parts(top_fd: int, parts: tuple) -> int | None:
    """A folder's fd, reached from ``top_fd`` one name at a time, each opened relative to its parent's fd with
    O_NOFOLLOW|O_DIRECTORY: a link anywhere on the way fails, so nothing outside the tree is reached. One fd is held at a time, so a 1,200-level tree stays under any open-file limit. None if it fails."""
    try:
        fd = os.dup(top_fd)
    except OSError:
        return None
    for name in parts:
        try:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
        except OSError:
            os.close(fd)
            return None
        os.close(fd)
        fd = child
    return fd


class _Cursor:
    """One open folder in a tree, moved by name: up by opening ".." and checking each step is the folder recorded on
    the way down, then down to a child relative to the current folder's fd; else from the top (_open_parts). One fd
    is held at a time, and a depth-first walk costs one open per step, not one per level (a 1,200-level tree),
    a sibling move included."""

    def __init__(self, top_fd: int):
        self.top, self.parts, self.fd = top_fd, None, None
        self.ids: dict[tuple, tuple[int, int]] = {}

    def at(self, parts: tuple) -> int | None:
        if parts == self.parts:
            return self.fd
        fd = self._move(parts) if self.fd is not None else None
        if fd is None:
            fd = _open_parts(self.top, parts)
        self.close()
        if fd is not None:
            info = os.fstat(fd)
            self.ids.setdefault(parts, (info.st_dev, info.st_ino))
            self.parts, self.fd = parts, fd
        return fd

    def _move(self, parts: tuple) -> int | None:
        """From the current folder to ``parts``: up by ".." to their common folder, each step checked against the
        folder recorded on the way down, then down one name at a time with O_NOFOLLOW|O_DIRECTORY. A move to a
        sibling costs two opens, not one per level. None if any step fails or does not match."""
        here, common = self.parts, 0
        while common < min(len(here), len(parts)) and here[common] == parts[common]:
            common += 1
        try:
            fd = os.dup(self.fd)
        except OSError:
            return None
        try:
            for depth in range(len(here) - 1, common - 1, -1):
                expect = self.ids.get(here[:depth])
                up = os.open("..", _DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = up
                info = os.fstat(fd)
                if expect is None or (info.st_dev, info.st_ino) != expect:
                    os.close(fd)
                    return None
            for depth in range(common, len(parts)):
                child = os.open(parts[depth], _DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
                if depth + 1 < len(parts):
                    info = os.fstat(fd)
                    self.ids.setdefault(parts[:depth + 1], (info.st_dev, info.st_ino))
            return fd
        except OSError:
            os.close(fd)
            return None

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
        self.parts, self.fd = None, None


_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
_NEW_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def _same(fd: int, expect: os.stat_result) -> bool:
    """The open ``fd`` is the entry the listing showed (same device and inode)."""
    try:
        info = os.fstat(fd)
    except OSError:
        return False
    return (info.st_dev, info.st_ino) == (expect.st_dev, expect.st_ino)


def _scan(fd: int) -> list[tuple[str, os.stat_result]] | None:
    """(name, lstat) of each entry of the folder ``fd``, sorted by name; None when it cannot be listed."""
    try:
        with os.scandir(fd) as entries:
            listed = list(entries)
    except OSError:
        return None
    found = []
    for entry in listed:
        try:
            found.append((entry.name, entry.stat(follow_symlinks=False)))
        except OSError:
            continue
    return sorted(found, key=lambda item: item[0])


def _open_listed(parent_fd: int, name: str, expect: os.stat_result) -> int | None:
    """The regular file ``name`` in ``parent_fd``, opened no-follow and checked to be the one the listing showed: a
    link or another file swapped in after the listing is never read. None otherwise.

    A hard link the agent made to an owner file passes this check (it is the listed regular file), and that is
    accepted, not refused by st_nlink: under an OS layer a link across
    hierarchies is denied, with no layer a restricting fs is refused before launch, and tier full already reads
    everything the owner can."""
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=parent_fd)
    except OSError:
        return None
    if _same(fd, expect) and stat.S_ISREG(os.fstat(fd).st_mode):
        return fd
    os.close(fd)
    return None


def _read_at(parent_fd: int, name: str, expect: os.stat_result) -> bytes | None:
    """The bytes of the listed regular file ``name`` in ``parent_fd`` (_open_listed), or None."""
    fd = _open_listed(parent_fd, name, expect)
    if fd is None:
        return None
    try:
        with os.fdopen(fd, "rb") as reader:
            return reader.read()
    except OSError:
        return None


def _copy_file_at(src_fd: int, name: str, expect: os.stat_result, dst_fd: int) -> bool:
    """Copy the listed regular file ``name`` from folder ``src_fd`` to a new file in folder ``dst_fd``: read through
    _open_listed, created O_EXCL|O_NOFOLLOW (a link put in its place is never written through), mode and times set on
    the new file's fd. False, with nothing left behind, when it cannot be done."""
    fd = _open_listed(src_fd, name, expect)
    if fd is None:
        return False
    try:
        new = os.open(name, _NEW_FILE_FLAGS, 0o600, dir_fd=dst_fd)
    except OSError:
        os.close(fd)
        return False
    try:
        with os.fdopen(fd, "rb") as reader, os.fdopen(new, "wb", closefd=False) as writer:
            shutil.copyfileobj(reader, writer)
        os.fchmod(new, stat.S_IMODE(expect.st_mode))
        os.utime(new, ns=(expect.st_atime_ns, expect.st_mtime_ns))
        return True
    except OSError:
        try:
            os.unlink(name, dir_fd=dst_fd)
        except OSError:
            pass
        return False
    finally:
        os.close(new)


def _chmod_at(parent_fd: int, name: str, expect: os.stat_result, mode: int) -> bool:
    """chmod the folder ``name`` in ``parent_fd`` without following a link: fchmodat(AT_SYMLINK_NOFOLLOW) where the
    platform has it (macOS, recent glibc); else an O_PATH|O_NOFOLLOW fd checked to be the folder the listing showed,
    chmodded through /proc/self/fd (Linux). False when it could not be done safely."""
    try:
        os.chmod(name, mode, dir_fd=parent_fd, follow_symlinks=False)
        return True
    except (NotImplementedError, ValueError):
        pass                    # Linux Python: "cannot use dir_fd and follow_symlinks together"
    except OSError:
        return False
    o_path = getattr(os, "O_PATH", None)
    if o_path is None or not os.path.isdir("/proc/self/fd"):
        return False
    try:
        fd = os.open(name, o_path | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), dir_fd=parent_fd)
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != (expect.st_dev, expect.st_ino):
            return False
        os.chmod(f"/proc/self/fd/{fd}", mode)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _listing(fd: int) -> list[tuple[str, os.stat_result]]:
    """(name, lstat) of each entry of the folder ``fd``, read relative to it."""
    try:
        with os.scandir(fd) as entries:
            listed = list(entries)
    except OSError:
        return []
    found = []
    for entry in listed:
        try:
            found.append((entry.name, entry.stat(follow_symlinks=False)))
        except OSError:
            continue
    return found


def _open_folders(top: Path) -> tuple[int | None, list]:
    """Give every real folder under ``top`` (``top`` included) the owner's rwx, top-down, so a folder is opened before
    it is listed, every one below ``top`` relative to its parent's fd. Returns (``top``'s fd, or None; and
    (parts, original mode, its lstat) for each folder changed, in the order opened)."""
    changed = []
    try:
        info = os.lstat(top)
    except OSError:
        return None, changed
    if not stat.S_ISDIR(info.st_mode):
        return None, changed
    original = stat.S_IMODE(info.st_mode)
    if original & 0o700 != 0o700 and _chmod_folder(top, original | 0o700):
        changed.append(((), original, info))
    try:
        top_fd = os.open(top, _DIR_FLAGS)
    except OSError:
        return None, changed
    pending, cursor = [()], _Cursor(top_fd)
    try:
        while pending:
            parts = pending.pop()
            fd = cursor.at(parts)
            if fd is None:
                continue
            for name, entry in _listing(fd):
                if not stat.S_ISDIR(entry.st_mode):
                    continue
                mode = stat.S_IMODE(entry.st_mode)
                if mode & 0o700 != 0o700 and _chmod_at(fd, name, entry, mode | 0o700):
                    changed.append((parts + (name,), mode, entry))
                pending.append(parts + (name,))
    finally:
        cursor.close()
    return top_fd, changed


def _restore_folders(top: Path, top_fd: int | None, changed: list) -> list[str]:
    """Put back each mode _open_folders changed, deepest first, relative to the parent's fd; closes ``top_fd``.
    Returns each folder it could not restore, relative to ``top``."""
    failed = []
    cursor = _Cursor(top_fd) if top_fd is not None else None
    try:
        for parts, mode, entry in reversed(changed):
            if not parts:
                ok = _chmod_folder(top, mode)
            else:
                parent = cursor.at(parts[:-1]) if cursor is not None else None
                ok = parent is not None and _chmod_at(parent, parts[-1], entry, mode)
            if not ok:
                failed.append("/".join(parts) or ".")
    finally:
        if cursor is not None:
            cursor.close()
        if top_fd is not None:
            os.close(top_fd)
    return failed


def _locked_folders(top: Path) -> list[str]:
    """Folders under ``top`` left without the owner's rwx (the agent made them read-only and the copy kept the mode),
    relative to ``top``: rm -rf fails on them, so the row names them."""
    locked, pending = [], [top]
    while pending:
        folder = pending.pop()
        try:
            info = os.lstat(folder)
        except OSError:
            continue
        if not stat.S_ISDIR(info.st_mode):
            continue
        if stat.S_IMODE(info.st_mode) & 0o700 != 0o700 and folder != top:
            locked.append(str(folder.relative_to(top)))
        try:
            with os.scandir(folder) as entries:
                pending.extend(Path(e.path) for e in entries if e.is_dir(follow_symlinks=False))
        except OSError:
            continue
    return sorted(locked)


def _scrub_files(top_fd: int, pairs, keep: int, chunk: int) -> bool:
    """Scrub every regular file below ``top_fd``, each folder reached and each file opened and replaced relative to
    its parent's fd (never by path)."""
    changed, pending, cursor = False, [()], _Cursor(top_fd)
    try:
        while pending:
            parts = pending.pop()
            fd = cursor.at(parts)
            if fd is None:
                continue
            for name, entry in _listing(fd):
                if stat.S_ISDIR(entry.st_mode):
                    pending.append(parts + (name,))
                elif stat.S_ISREG(entry.st_mode):
                    changed = _scrub_file_at(fd, name, entry, pairs, keep, chunk) or changed
    finally:
        cursor.close()
    return changed


def _scrub_file_at(fd: int, name: str, expect: os.stat_result, pairs, keep: int, chunk: int) -> bool:
    """Replace every login value in the file ``name`` of folder ``fd`` by its name, in bounded chunks, a value that
    straddles two chunks kept whole; the staged copy keeps the file's mode. A file that is not the regular
    file listed, or that cannot be read or rewritten, is removed, since it might hold one. Returns whether it changed."""
    staged = name + ".scrub-" + secrets.token_hex(4)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    try:
        src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | cloexec, dir_fd=fd)
        with os.fdopen(src, "rb") as reader:
            info = os.fstat(reader.fileno())
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (expect.st_dev, expect.st_ino):
                raise OSError("not the regular file listed")
            dst = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | cloexec, 0o600, dir_fd=fd)
            with os.fdopen(dst, "wb") as writer:
                os.fchmod(writer.fileno(), stat.S_IMODE(info.st_mode))   # a 0600 file stays 0600
                hit, carry = False, b""
                while True:
                    block = reader.read(chunk)
                    buf = carry + block
                    for value, mark in pairs:
                        if value in buf:
                            hit = True
                            buf = buf.replace(value, mark)
                    if not block:
                        writer.write(buf)
                        break
                    cut = max(0, len(buf) - keep)
                    writer.write(buf[:cut])
                    carry = buf[cut:]
        if hit:
            os.replace(staged, name, src_dir_fd=fd, dst_dir_fd=fd)
            return True
        os.unlink(staged, dir_fd=fd)
        return False
    except OSError:
        for leftover in (staged, name):
            try:
                os.unlink(leftover, dir_fd=fd)
            except OSError:
                pass
        return True


def _run_secrets(rt) -> dict[str, str]:
    """What the scrub removes: every login value the run is given (a name with KEY, TOKEN or SECRET, 8+ chars), and
    the userinfo of a proxy URL it is given (user:password@), which is a credential too."""
    from urllib.parse import urlsplit
    found = {}
    for name, value in agent_env(rt).items():
        if _secret(name) and len(value) >= 8:
            found[name] = value
        elif name.lower().endswith("_proxy") and "@" in value:
            try:
                userinfo = urlsplit(value).netloc.rpartition("@")[0]
            except ValueError:
                continue
            if userinfo:
                # The full user:pass@ form always; the password alone only when as long as a login value, so a short
                # one does not redact every match of it in the run's output.
                found[f"{name} userinfo"] = userinfo + "@"
                password = userinfo.partition(":")[2]
                if len(password) >= 8:
                    found[f"{name} password"] = password
    return found


def _secret(name: str) -> bool:
    return any(part in name for part in ("KEY", "TOKEN", "SECRET"))


def _run_task(config: dict, task: dict, root: Path, out: Path, claude: str, env: dict[str, str],
              left: list | None = None) -> dict:
    fixture = root / task["fixture"]
    private_dirs(out.parent)                      # .ritma/bench/<run>/<i>-<manifest> 0700
    out.mkdir(mode=0o700)
    held = fs_sandbox.launch_refusal(config)      # every launcher, the improve probe too
    if held is not None:
        return {"id": task["id"], "status": "refused", "passed": False, "reason": held}
    rt = runtime(config["target"])
    cmd = rt.argv(config, task["prompt"], claude)
    seconds = (config.get("limits") or {}).get("max_seconds", MAX_SECONDS)
    killed = False
    with contextlib.ExitStack() as stack:
        tmp = _temp_dir(stack, "ritma-bench-", left)   # _discard: no recursion (1,200 levels), never raises
        ws, agent_tmp = Path(tmp) / "ws", Path(tmp) / "agent-tmp"
        # The check judges against a private copy taken before the agent starts, never the task file's.
        # It is kept outside the run tree, not beside the workspace, so `../pristine` cannot rewrite it.
        pristine = _temp_dir(stack, "ritma-pristine-", left) / "pristine"
        _copy(fixture, pristine)
        _copy(fixture, ws)
        agent_tmp.mkdir()
        # Claude Code keeps its commands' output in CLAUDE_CODE_TMPDIR, by default a folder in /tmp whatever TMPDIR says;
        # the OS layer lets a run write only to TMPDIR, so both are the run's own folder.
        own_tmp = {name: str(agent_tmp) for name in ("TMPDIR", "CLAUDE_CODE_TMPDIR")
                   if name == "TMPDIR" or rt.target == "claude-code"}
        run_env = {**agent_env(rt), **own_tmp, **(rt.prepare(config, ws) if rt.prepare else {})}
        marked = config.get("sandbox") if isinstance(config.get("sandbox"), dict) else {}
        layer2, launch_r, launch_w = None, None, None
        if marked.get("fs") is not None:
            # Layer 2: a compiled fs runs inside the host's OS layer wherever one exists (launch_refusal already
            # refused a restricting fs on a host without one). The task check runs inside it too. Its rules sit in a
            # dir outside the run tree.
            layer, _ = fs_sandbox.os_layer()
            layer2 = layer
            if layer is not None:
                state = str(_temp_dir(stack, "ritma-layer2-", left))
                launch_r, launch_w = os.pipe()
                stack.callback(os.close, launch_r)
                held_w = [launch_w]   # closed once: here after the start, or by the stack on an early return
                stack.callback(lambda: held_w and os.close(held_w.pop()))
                try:
                    cmd, added = fs_sandbox.wrap(cmd, layer, ws=ws, tmp=agent_tmp, scope=marked["fs"],
                                                 home=run_env.get("HOME") or os.path.expanduser("~"), state=state,
                                                 deny=[pristine.parent], runtime=shutil.which(cmd[0]) or cmd[0],
                                                 env=run_env, launch_fd=launch_w)
                    run_env.update(added)
                except fs_sandbox.LayerRefused as exc:
                    return {"id": task["id"], "status": "refused", "passed": False, "reason": str(exc),
                            "log": str(out / "stream.jsonl")}
        write_private(out / "argv.json", json.dumps(cmd, indent=2) + "\n")   # record files 0600
        started = time.monotonic()
        with open_private(out / "stream.jsonl") as log, open_private(out / "stderr.txt") as err:
            try:
                proc, status_r, alive_w = _start(cmd, cwd=ws, env=run_env, stdin=subprocess.DEVNULL, stdout=log,
                                                 stderr=err, carry=() if launch_w is None else (launch_w,))
            except OSError as exc:
                return {"id": task["id"], "status": "error", "passed": False,
                        "started": False, "charged_usd": 0.0,
                        "reason": f"{rt.binary} did not start: {exc.strerror}", "log": str(out / "stream.jsonl")}
            if launch_w is not None:  # the wrapper holds its own copy now: EOF comes when it execs or ends
                os.close(held_w.pop())
            try:
                report = _await_status(status_r, seconds)
                killed = report is None
                reaped = _reap_group(proc)  # unconditionally: a process the agent left running ends here
                if killed:
                    report = _await_status(status_r, GRACE_SECONDS) or b""  # anchor reaped: its report, or nothing
            except BaseException:
                # An interrupt or an error never leaves the anchor or the run behind. While the anchor is
                # unreaped (alive, or a zombie the agent killed) its id still pins the group, so the group is
                # SIGKILLed first and then reaped: an agent that ignores SIGTERM and killed its own anchor cannot
                # outlive the bench. returncode, never
                # poll(): only a reap sets it, and nothing is signalled once the anchor is reaped.
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass  # macOS refuses a group of zombies only; the reap below still waits for the anchor
                    _reap_group(proc)
                raise
            finally:
                os.close(status_r)
                os.close(alive_w)  # after the reap: an anchor still alive (a failed reap) now exits on EOF
            if not reaped:  # something of the run may still write to the workspace: never check it
                return {"id": task["id"], "status": "error", "passed": False,
                        "reason": f"{rt.binary}: the run's group did not end", "log": str(out / "stream.jsonl")}
            code, start_error = _status(report)
            if start_error is not None:
                return {"id": task["id"], "status": "error", "passed": False,
                        "started": False, "charged_usd": 0.0,
                        "reason": f"{rt.binary} did not start: {start_error}", "log": str(out / "stream.jsonl")}
            if code is None and not killed:  # the anchor ended without a valid report
                return {"id": task["id"], "status": "error", "passed": False,
                        "reason": f"{rt.binary}: the run reported no status", "log": str(out / "stream.jsonl")}
            if launch_r is not None:
                # Inside the OS layer the anchor saw the wrapper start, not the CLI. The wrapper's own report decides,
                # never the CLI's stderr or exit code; an unreadable report is charged as a run.
                data = _await_status(launch_r, GRACE_SECONDS)
                launched, why = ("unknown", None) if data is None else _launch_report(data)
                if launched == "refused":
                    # The OS layer refused before the CLI started: nothing ran, so nothing is charged.
                    return {"id": task["id"], "status": "refused", "passed": False,
                            "reason": f"sandbox.fs: layer 2 ({layer2}) refused before launch; nothing was started",
                            "log": str(out / "stream.jsonl")}
                if launched == "not-started":
                    return {"id": task["id"], "status": "error", "passed": False,
                            "started": False, "charged_usd": 0.0,
                            "reason": f"{rt.binary} did not start: {why}", "log": str(out / "stream.jsonl")}
        duration = time.monotonic() - started
        check = run_check(task, ws, pristine, env, layer=layer2, deny=[pristine.parent], left=left)
        unkept = _keep(ws, out / "workspace")
    write_private(out / "check.txt", check["output"])
    # The step digests bench-replay compares; a log that does not rebuild is recorded, not fatal.
    try:
        write_private(out / "replay.json", json.dumps(replay.record(out, task["prompt"]), indent=2) + "\n")
        replayed: dict = {}
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        replayed = {"replay_error": str(exc)}
    metrics = rt.accounting(out / "stream.jsonl")
    max_steps = (config.get("limits") or {}).get("max_turns")
    stop_reason = (f"stop_rule.max_steps={max_steps} reached"
                   if metrics.get("result_subtype") == "error_max_turns" and max_steps is not None else None)
    return {**replayed, "id": task["id"], "status": "ran", "passed": check["passed"] and stop_reason is None,
            **({"reason": stop_reason} if stop_reason else {}), "check_exit": check["exit"],
            "report": check["report"], "refused_changes": check["refused"],
            "exit_code": code, "killed": killed, **metrics,
            "seconds": round(duration, 1), "log": str(out / "stream.jsonl"), "log_sha256": _sha(out / "stream.jsonl"),
            **({"workspace_unkept": unkept} if unkept else {})}


def _charge(row: dict, config: dict) -> float:
    """What a run counts against the total: its cost, or (no result event: killed; or a cost that is not a finite
    number >= 0) its whole budget, so the total stays an upper bound."""
    cost = row.get("cost_usd")
    row["charged_usd"] = cost if usd_cost(cost) else (config.get("limits") or {}).get("max_budget_usd", 0)
    return row["charged_usd"]


def _run_id() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(4)


def load_tasks(tasks_path: str) -> tuple[Path, list[dict]]:
    """(the task file's directory, its tasks). Raises ValueError naming the field."""
    root = Path(tasks_path).resolve().parent
    data, errors = load(read_limited(tasks_path))
    tasks: list[dict] = []
    if not errors:
        tasks, errors = check_tasks(data, root)
    if errors:
        raise ValueError("; ".join(f"{tasks_path}: {e}" for e in errors))
    return root, tasks


def tasks_digest(tasks_path: str) -> str:
    """The task file and every fixture file it names: a change to either is a different task set."""
    root, tasks = load_tasks(tasks_path)
    files = {}
    for task in tasks:
        for path in sorted((root / task["fixture"]).rglob("*")):
            if path.is_file() and not any(part in ("__pycache__", ".pytest_cache") for part in path.parts):
                files[str(path.relative_to(root))] = _sha(path)
    body = json.dumps({"tasks": Path(tasks_path).read_text(encoding="utf-8"), "files": files}, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# Targets whose CLI reports tokens and no cost: a spend cap cannot bound them, a run count does.
UNMETERED = frozenset({"codex", "cursor"})


class OverBudget(ValueError):
    """A probe that could take the total spend over --max-total-usd; it is not launched."""


class Probe:
    """A real probe for ``ritma improve --probe bench``: each call runs one manifest on every task.

    ``target`` is the build target and CLI (claude-code, codex, cursor). On claude-code each manifest must
    declare ``model.budget.max_usd``, and a probe is launched only if the spend so far plus its worst case
    (that budget times the tasks) stays within ``max_total_usd``; otherwise OverBudget, and nothing runs. A
    run with background agents can overshoot its own budget, so the cap is the plan, and ``spent_usd`` is
    what the runs report (a killed run is charged its whole budget). codex and cursor report no cost (a plan
    login is not metered in dollars), so there ``max_runs`` is required and a spend cap is refused: a probe is
    launched only if the runs so far plus its tasks stay within ``max_runs``. ``max_runs`` bounds claude-code too.
    """

    def __init__(self, tasks_path: str, *, max_total_usd: float | None = None, max_runs: int | None = None,
                 claude: str = "claude", logs: str = LOGS, target: str = "claude-code"):
        preflight()
        if max_runs is not None and (not isinstance(max_runs, int) or isinstance(max_runs, bool) or max_runs < 1):
            raise ValueError("--max-runs: give a number of runs of at least 1")
        if target in UNMETERED:
            if max_runs is None:
                raise ValueError(f"--max-runs: required with --probe bench on {target}, which reports no cost, "
                                 "so a spend cap cannot bound it")
            if max_total_usd is not None:
                raise ValueError(f"--max-total-usd: {target} reports no cost, so it cannot bound the probe; use --max-runs")
        elif not usd_cap(max_total_usd):
            raise ValueError("--max-total-usd: the bench probe calls a model; give a finite total spend cap above 0")
        self.root, self.tasks = load_tasks(tasks_path)
        self.env = child_env()
        refused = {t["id"]: why for t in self.tasks if (why := known_negative(t, self.root, self.env))}
        if refused:
            raise ValueError("; ".join(f"{tasks_path}: task {tid}: {why}" for tid, why in refused.items()))
        self.target, self.claude, self.max_total_usd, self.max_runs = target, claude, max_total_usd, max_runs
        self.logs = Path(logs) / _run_id()
        self.spent, self.calls, self.probes = 0.0, 0, []
        self._seen: dict[str, dict[str, bool]] = {}  # config digest -> its probe, so a manifest runs once per probe

    def worst_usd(self, data: dict) -> float:
        """One probe's worst-case spend for a manifest: its per-run budget times the tasks (0 when unmetered)."""
        if self.target in UNMETERED:
            return 0.0
        config, errors = build(data, self.target)
        return 0.0 if errors else ((config.get("limits") or {}).get("max_budget_usd") or 0) * len(self.tasks)

    def __call__(self, data: dict, label: str) -> dict[str, bool]:
        config, errors = build(data, self.target)
        if errors:
            raise ValueError("; ".join(map(str, errors)))
        key = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        if key in self._seen:
            return dict(self._seen[key])
        if self.max_runs is not None and self.calls + len(self.tasks) > self.max_runs:
            raise OverBudget(f"--max-runs {self.max_runs}: ran {self.calls}, and this probe needs {len(self.tasks)} more")
        if self.target not in UNMETERED:
            budget = (config.get("limits") or {}).get("max_budget_usd")
            if budget is None:
                raise ValueError("model.budget.max_usd: the bench probe needs a per-run budget to bound its spend")
            worst = budget * len(self.tasks)
            if self.spent + worst > self.max_total_usd:
                raise OverBudget(f"--max-total-usd {self.max_total_usd}: spent ${self.spent:.4f}, and this probe "
                                 f"could cost ${worst:.4f} ({len(self.tasks)} tasks at ${budget})")
        # A refused run launches nothing, so it is neither a call nor a charge: the probe refuses by name, and
        # improve refuses the whole run on its input probe.
        held = fs_sandbox.launch_refusal(config)
        if held is not None:
            raise ValueError(held)
        out = self.logs / f"{len(self.probes)}-{_slug(label)}"
        passed, charged = {}, 0.0
        for task in self.tasks:
            row = run_task(config, task, self.root, out / task["id"], self.claude, self.env)
            if row.get("status") == "refused" or row.get("started") is False:
                # It started nothing: no call, no charge. The rows that ran before it stay charged, so the total
                # still bounds what was spent.
                self.spent += charged
                raise ValueError(row.get("reason") or "refused before launch")
            self.calls += 1
            charged += _charge(row, config)
            passed[task["id"]] = row["passed"]
        self.spent += charged
        self.probes.append({"probe": label, "passed": sum(passed.values()), "total": len(passed),
                            "charged_usd": round(charged, 6), "logs": str(out)})
        self._seen[key] = dict(passed)
        return passed


def _over_cap(spent: float, config: dict, cap: float) -> str | None:
    """Why bench launches no further run under ``cap``, or None. Planned as Probe plans: the spend so far plus
    the run's declared budget must fit."""
    budget = config["limits"]["max_budget_usd"]     # bench() refuses a cap on a manifest without one
    if spent + budget > cap:
        return (f"total spend ${spent:.4f} plus this run's budget ${budget} would be over --max-total-usd {cap}")
    return None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-") or "x"


def bench(manifests: list[tuple[str, str]], tasks_path: str, *, claude: str = "claude", logs: str = LOGS,
          max_total_usd: float | None = None, target: str = "claude-code") -> dict:
    """The result for (path, text) manifests on a task file. Raises ValueError on invalid input, before any run.

    With ``max_total_usd``, every manifest must declare a per-run budget and the target must report cost (else
    ValueError, before any run: a run whose cost is unknown is charged its budget, so without one the cap could not
    bound the spend), and a run starts only if the spend so far plus its budget stays within
    the cap. A run with background agents can
    report more than its own budget, so the cap is the plan and ``spent_usd`` is what the runs report."""
    preflight()
    if max_total_usd is not None and not usd_cap(max_total_usd):
        raise ValueError(f"--max-total-usd: give a finite total spend cap above 0, got {max_total_usd!r}")
    if max_total_usd is not None and target in UNMETERED:
        raise ValueError(f"--max-total-usd: {target} reports no cost, so a spend cap cannot bound it; "
                         "the run count and stop_rule.max_seconds do")
    configs = []
    for path, text in manifests:
        data, errors = load(text)
        config = None
        if not errors:
            config, errors = build(data, target)
        if errors:
            raise ValueError("; ".join(f"{path}: {e}" for e in errors))
        if max_total_usd is not None and (config.get("limits") or {}).get("max_budget_usd") is None:
            raise ValueError(f"{path}: model.budget.max_usd: a bench under --max-total-usd needs a per-run budget "
                             "to bound its spend (a run whose cost is unknown is charged its budget)")
        configs.append((path, config))
    root, tasks = load_tasks(tasks_path)
    env = child_env()
    refused = {t["id"]: why for t in tasks if (why := known_negative(t, root, env))}
    run_id = _run_id()
    base = Path(logs) / run_id
    spent, calls, results = 0.0, 0, []
    for i, (path, config) in enumerate(configs):
        rows = []
        # A restricting sandbox.fs that no layer enforces launches nothing; network and tier only warn.
        held = fs_sandbox.launch_refusal(config)
        for line in fs_sandbox.warnings(config):
            print(f"{path}: {line}", file=sys.stderr)
        for task in tasks:
            if held is not None:
                rows.append({"id": task["id"], "status": "refused", "passed": False, "reason": held})
            elif task["id"] in refused:
                rows.append({"id": task["id"], "status": "refused", "passed": False, "reason": refused[task["id"]]})
            elif max_total_usd is not None and (over := _over_cap(spent, config, max_total_usd)):
                rows.append({"id": task["id"], "status": "skipped", "passed": False, "reason": over})
            else:
                row = run_task(config, task, root, base / f"{i}-{_slug(config['name'])}" / task["id"], claude, env)
                if row.get("status") != "refused" and row.get("started") is not False:  # no start: no call/charge
                    calls += 1
                    spent += _charge(row, config)
                rows.append(row)
        passed = sum(r["passed"] for r in rows)
        results.append({"manifest": path, "name": config["name"], "model": config["model"],
                        "config_sha256": hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
                        "passed": passed, "total": len(rows),
                        "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rows), 6), "tasks": rows})
    return {"version": VERSION, "runtime": target, "claude": claude, "run": run_id, "logs": str(base),
            "tasks_sha256": tasks_digest(tasks_path),  # the task file and every fixture file
            "model_calls": calls, "spent_usd": round(spent, 6), "refused": refused, "results": results}


def table(result: dict) -> str:
    """Per task, per manifest: pass, turns, cost, seconds."""
    def cell(row: dict) -> str:
        if row["status"] != "ran":
            return f"{row['status'].upper():<6}{'':>5}{'':>9}{'':>7}"
        turns = "-" if row["turns"] is None else str(row["turns"])
        cost = "-" if row["cost_usd"] is None else f"${row['cost_usd']:.4f}"
        mark = "PASS" if row["passed"] else ("KILL" if row["killed"] else "FAIL")
        return f"{mark:<6}{turns:>5}{cost:>9}{row['seconds']:>7.1f}"

    ids = [r["id"] for r in result["results"][0]["tasks"]] if result["results"] else []
    width = max([len("task")] + [len(i) for i in ids] + [len("total")])
    head = f"{'task':<{width}}" + "".join(f" | {r['name'][:27]:<27}" for r in result["results"])
    sub = f"{'':<{width}}" + " | pass  turns     cost    sec" * len(result["results"])
    lines = [head, sub, "-" * len(sub)]
    for n, tid in enumerate(ids):
        lines.append(f"{tid:<{width}}" + "".join(f" | {cell(r['tasks'][n])}" for r in result["results"]))
    lines.append("-" * len(sub))
    lines.append(f"{'total':<{width}}" + "".join(
        f" | {str(r['passed']) + '/' + str(r['total']):<6}{'':>5}{'$' + format(r['cost_usd'], '.4f'):>9}"
        f"{sum(t.get('seconds') or 0 for t in r['tasks']):>7.1f}" for r in result["results"]))
    summary = f"model calls: {result['model_calls']}  spent: ${result['spent_usd']:.4f}"
    if Path(result["logs"]).is_dir():
        summary += f"  logs: {result['logs']}"
    lines.append(summary)
    for tid, why in result["refused"].items():
        lines.append(f"refused {tid}: {why}")
    for r in result["results"]:          # name pre-launch failures and declared stop rules, not just FAIL
        for row in r["tasks"]:
            if row.get("reason") and row["id"] not in result["refused"]:
                lines.append(f"{row['status']} {row['id']} ({r['name']}): {row['reason']}")
    return "\n".join(lines) + "\n"


def command(args) -> int:
    try:
        preflight()
    except ValueError as exc:
        print(f"bench: {exc}", file=sys.stderr)
        return 1
    manifests = []
    for path in args.manifests:
        try:
            manifests.append((path, read_limited(path)))
        except (OSError, UnicodeError, ValueError) as exc:
            print(f"{path}: cannot read: {exc}", file=sys.stderr)
            return 2
    if args.target in UNMETERED and args.max_total_usd is not None:
        print(f"bench: --max-total-usd: {args.target} reports no cost, so a spend cap cannot bound it; "
              "the run count and stop_rule.max_seconds do", file=sys.stderr)
        return 1
    rt = runtime(args.target)
    claude = args.claude or os.environ.get(rt.env) or rt.binary
    try:
        result = bench(manifests, args.tasks, claude=claude, logs=args.logs, max_total_usd=args.max_total_usd,
                       target=args.target)
    except (OSError, UnicodeError) as exc:
        print(f"bench: cannot read: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"bench: {exc}", file=sys.stderr)
        return 1
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(table(result))
    # Exit 0 needs a bench result: at least one run, and a verdict for each run that was launched. A refused run and
    # an error (never started, group did not end, no status) have none; a skip is the user's own spend cap.
    statuses = {row["status"] for item in result["results"] for row in item["tasks"]}
    return int("ran" not in statuses or bool(statuses & {"refused", "error"}))
