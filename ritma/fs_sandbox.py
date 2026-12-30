"""D7: compile and enforce ``sandbox.fs``.

Files and tests named d7 belong to this sandbox: layer 1 is the CLI's own path rules, layer 2 the OS layer around the whole process tree.

A restricting ``sandbox.fs`` either compiles to a restriction some layer enforces at run time, or nothing launches.

- Scopes: ``fs.read`` / ``fs.write`` are paths relative to the work dir. Each is normalised; one that leaves the work
  dir (absolute, ``..`` past it, ``~``) or holds a glob is refused by name at build, never widened or dropped.
  ``fs.write`` must lie inside ``fs.read``; ``tier: read_only`` with a write scope is a contradiction.
- Layer 1, claude-code: Claude Code's own path rules. Bare file tools are not pre-approved; ``Edit(./<scope>/**)``
  (which covers Write) and ``Read(./<scope>/**)`` are. Under ``--permission-prompts none`` a call no rule allows is
  denied. Allow-only: a deny on the work dir's parent would deny the workspace too (seen in a probe).
- Layer 2, an OS layer around the whole CLI process tree, is required when Bash is in the session, since path
  rules bind file tools only. ``os_layer()`` says whether one is available here; without one such a run is refused
  by name before launch.
"""
from __future__ import annotations

import json
import os
import posixpath
import sys
from typing import Any

from ritma.errors import ValidationError

GLOB = set("*?[]{}")
# The only characters a scope may hold: a scope is spliced into a rule like Edit(./<scope>/**),
# so a comma or a parenthesis would inject another rule.
SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-")
# Claude Code tools that the fs scope replaces with path rules.
WRITE_TOOLS = ("Write", "Edit", "NotebookEdit", "MultiEdit")
READ_TOOLS = ("Read", "Glob", "Grep")
# Claude Code tools that touch no file: path rules have nothing to bind there.
NO_FILE_TOOLS = ("TaskCreate", "TaskList", "TaskUpdate", "WebFetch", "Agent")


def restricting(fs: Any) -> bool:
    """Every declared fs restricts: there is no value that means "everything" (an entry outside is refused)."""
    return isinstance(fs, dict) and bool(fs)


def scopes(fs: dict, tier: str | None) -> tuple[dict[str, list[str]] | None, list[ValidationError]]:
    """The normalised {read, write} scopes (relative, "." for the work dir), or the refusals naming each entry."""
    errors: list[ValidationError] = []
    out: dict[str, list[str]] = {}
    for key in ("read", "write"):
        kept: list[str] = []
        for entry in fs.get(key, []):
            path = f"sandbox.fs.{key}"
            if not isinstance(entry, str) or not set(entry) <= SAFE:
                errors.append(ValidationError(path, "an entry holds a character outside [A-Za-z0-9._/-]; refused"))
                continue
            if not entry or entry.startswith(("/", "~")) or GLOB & set(entry):
                errors.append(ValidationError(path, f"{entry!r}: only a path relative to the work dir compiles (no absolute "
                                                    "path, ~ or glob); refused"))
                continue
            norm = posixpath.normpath(entry)
            if norm == ".." or norm.startswith("../"):
                errors.append(ValidationError(path, f"{entry!r}: leaves the work dir; refused"))
                continue
            if norm not in kept:
                kept.append(norm)
        out[key] = kept
    if errors:
        return None, errors
    if "read" not in fs:
        out["read"] = ["."]          # reads were not limited: the work dir is the read scope, and write lies in it
    for entry in out["write"]:
        if not any(entry == r or r == "." or entry.startswith(r + "/") for r in out["read"]):
            errors.append(ValidationError("sandbox.fs.write", f"{entry!r}: not readable (outside fs.read); refused"))
    if tier == "read_only" and out["write"]:
        errors.append(ValidationError("sandbox.fs.write", "tier read_only with a write scope is contradictory; refused"))
    return (None, errors) if errors else (out, [])


def rule(tool: str, scope: str) -> str:
    return f"{tool}(./**)" if scope == "." else f"{tool}(./{scope}/**)"


def layer_one(allowed: list[str], scope: dict[str, list[str]]) -> list[str]:
    """allowed_tools with bare file tools replaced by path rules: Edit(...) for each write scope, Read(...) for each
    read scope. Only a tool the session pre-approves gets its rules (approval "always" pre-approves none)."""
    kept = [t for t in allowed if t not in WRITE_TOOLS + READ_TOOLS]
    if any(t in WRITE_TOOLS for t in allowed):
        kept += [rule("Edit", s) for s in scope["write"]]
    if any(t in READ_TOOLS for t in allowed) or any(t in WRITE_TOOLS for t in allowed):
        kept += [rule("Read", s) for s in scope["read"]]
    return kept


def _landlock_abi() -> tuple[int | None, str]:
    """Landlock's ABI version from the kernel, or None and why (ENOSYS: not built; EOPNOTSUPP: disabled)."""
    import ctypes
    import errno
    numbers = {"x86_64": 444, "aarch64": 444, "arm64": 444}
    number = numbers.get(os.uname().machine)
    if number is None:
        return None, f"landlock: unknown syscall number on {os.uname().machine}"
    libc = ctypes.CDLL(None, use_errno=True)
    abi = libc.syscall(number, None, ctypes.c_size_t(0), ctypes.c_uint32(1))   # LANDLOCK_CREATE_RULESET_VERSION
    if abi < 0:
        code = ctypes.get_errno()
        return None, f"landlock {errno.errorcode.get(code, code)}"
    return abi, ""


def os_layer_causes(tools: list[str], mcp_servers, scope: dict[str, list[str]]) -> list[str]:
    """Why a compiled fs also needs the OS layer: path rules bind Claude Code's file tools only (§4). Bash runs any
    command; an MCP server is a process of its own that touches files unchecked; and a narrow
    fs.read is not enforced by path rules, since the CLI reads in the work dir without an allow rule (real-CLI
    probe)."""
    causes = []
    if "Bash" in tools:
        causes.append("bash in the session")
    servers = set(mcp_servers or ())
    # An mcp__<server>__<tool> is the server's cause only when the config names that server; otherwise nothing
    # accounts for it, and it is a tool path rules do not bind.
    unbound = [t for t in tools if t != "Bash" and t not in WRITE_TOOLS + READ_TOOLS + NO_FILE_TOOLS
               and not (t.startswith("mcp__") and t[5:].partition("__")[0] in servers)]
    if unbound:
        # A tool path rules do not bind may touch files unchecked: only the OS layer holds it.
        causes.append(f"a tool path rules do not bind ({', '.join(sorted(unbound))})")
    if mcp_servers:
        causes.append("an mcp server in the session")
    if scope["read"] != ["."]:
        causes.append("a narrow fs.read")
    return causes


SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# The owner's credential stores under HOME: layer 2 makes them unreadable and unwritable.
CREDENTIAL_PATHS = (".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".config/gcloud", ".config/gh",
                    ".password-store", ".netrc", ".git-credentials", ".npmrc", ".pypirc", ".pgpass", ".vault-token",
                    ".cargo/credentials", ".cargo/credentials.toml", ".terraform.d", ".codex", ".config/rclone",
                    ".bash_history", ".zsh_history", ".python_history", ".node_repl_history", ".psql_history",
                    ".mysql_history", ".lesshst")
# The owner's own CLI config under HOME: a run never reads or writes it (it holds hooks and settings).
OWNER_CLI = (".claude", ".claude.json")
# Launch services and scripting start or drive a process outside the sandbox.
LAUNCHERS = ("/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript", "/usr/bin/osacompile")
# Linux layer 2 reads: the system, never HOME as a whole.
SYSTEM_READ = ("/usr", "/lib", "/lib64", "/lib32", "/bin", "/sbin", "/etc", "/opt", "/nix", "/proc", "/sys", "/dev")
DEVICES = ("/dev/null", "/dev/zero", "/dev/tty", "/dev/urandom", "/dev/random")
_QUOTABLE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-+@~,: ")


class LayerRefused(Exception):
    """A layer-2 rule could not be written for this run; the run is refused, never launched unconfined."""


def os_layer() -> tuple[str | None, str]:
    """(the OS layer this host wraps a run in, or None; why not): Seatbelt on macOS where sandbox-exec exists,
    Landlock (ABI >= 1) on Linux. Without one, a run that needs it is refused, never run unconfined."""
    if sys.platform == "linux":
        abi, why = _landlock_abi()
        return ("landlock", "") if abi is not None and abi >= 1 else (None, why or "landlock ABI 0")
    if sys.platform == "darwin":
        return ("seatbelt", "") if os.path.exists(SANDBOX_EXEC) else (None, f"sandbox-exec missing ({SANDBOX_EXEC})")
    return None, f"no OS layer on {sys.platform}"


def _real(path) -> str:
    return os.path.realpath(str(path))


def _quoted(path: str) -> str:
    if not set(path) <= _QUOTABLE:
        raise LayerRefused("sandbox.fs: a run path holds a character the Seatbelt profile cannot quote; refused")
    return f'"{path}"'


def _in(ws: str, scope: str) -> str:
    return ws if scope == "." else os.path.join(ws, scope)


def seatbelt_profile(*, ws, tmp, scope: dict[str, list[str]], home, config, deny=()) -> str:
    """The macOS layer-2 profile, written fresh for one run. Every write is denied but the work dir's write scopes,
    the run's TMPDIR, the run's own CLI config dir and a few devices; reads inside the work dir follow fs.read.
    Seatbelt lets a later rule win, so the narrowing denies come after every allow:
    - the owner's credential paths, keychains and CLI config (~/.claude, ~/.claude.json), and each
      ``deny`` path (the pristine copy): neither readable nor writable;
    - what allow-default leaves open: starting a process outside the sandbox through launch services or
      scripting, apple events, preference writes (`defaults write`), hard links (a link to a file outside reads it
      through a path inside), tty ioctls (typing into the owner's terminal), localhost services, and the keychain's
      tool and services.
    Paths are real paths (/var is a link to /private/var)."""
    w, home_r = _real(ws), _real(home)
    writes = [_in(w, s) for s in scope["write"]] + [_real(tmp), _real(config)]
    lines = ["(version 1)", "(allow default)", "(deny file-write*)",
             "(allow file-write* " + " ".join(f"(subpath {_quoted(p)})" for p in writes)
             + ' (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper")'
             + ' (literal "/dev/tty") (regex #"^/dev/fd/"))',
             f"(deny file-read* (subpath {_quoted(w)}))",
             f"(allow file-read* (literal {_quoted(w)}) "
             + " ".join(f"(subpath {_quoted(_in(w, s))})" for s in scope["read"]) + ")"]
    owner = [os.path.join(home_r, n) for n in CREDENTIAL_PATHS + OWNER_CLI + ("Library/Keychains",)]
    for path in owner + ["/Library/Keychains"] + [_real(d) for d in deny]:
        lines.append(f"(deny file-read* file-write* (subpath {_quoted(path)}))")
    lines += ['(deny process-exec ' + " ".join(f'(literal "{p}")' for p in LAUNCHERS) + ')',
              # A copied launcher has another path: deny what it would use, not only where it lives.
              "(deny job-creation)",
              '(deny mach-lookup (global-name "com.apple.coreservices.launchservicesd")'
              ' (global-name "com.apple.CoreServices.coreservicesd") (global-name "com.apple.lsd.mapdb")'
              ' (global-name "com.apple.lsd.modifydb"))',
              '(deny process-exec (literal "/usr/bin/security"))',
              '(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd")'
              ' (global-name "com.apple.secd"))',
              "(deny appleevent-send)", "(deny user-preference-write)", "(deny file-link)",
              '(deny file-ioctl (regex #"^/dev/(tty|pty|ttys)"))',
              "(deny process-info*)",
              "(deny signal)",
              '(deny mach-lookup (global-name "com.apple.pasteboard.1"))',
              *(f'(deny network-outbound (remote {kind} "localhost:*"))' for kind in ("ip", "tcp", "udp")),
              # The owner's ssh-agent, docker and every other local socket: only the resolver reopens (round 2).
              '(deny network-outbound (remote unix-socket (path-regex #"^/")))',
              '(allow network-outbound (literal "/private/var/run/mDNSResponder"))',
              # Close the whole operation first: 'others' is a target category, not a default deny.
              # Do not reopen pgrp: callers may share a group with unconfined processes. Children and inherited
              # same-sandbox cover the run's processes even when shells create new process groups.
              *(f'(allow {op} (target {target}))' for op in ('process-info*', 'signal')
                for target in ('self', 'children', 'same-sandbox'))]
    return "\n".join(lines) + "\n"


def landlock_rules(*, ws, tmp, scope: dict[str, list[str]], config, home=None, runtime: str | None = None) -> dict:
    """The Linux layer-2 rule set: reads on the system dirs, the Python and runtime installs, the read scopes and the
    run's own CLI config dir; writes on the write scopes, TMPDIR and that config dir. Nothing under the owner's HOME
    is granted, so its credentials and CLI config are out of reach. Landlock is allow-only: it grants what exists,
    and links or renames across directories are refused by the kernel (no REFER right is granted)."""
    w = _real(ws)
    installs = [_real(sys.prefix), _real(sys.base_prefix)]
    if runtime:
        installs.append(os.path.dirname(_real(runtime)))
    read = [p for p in SYSTEM_READ if os.path.exists(p)] + installs + [_in(w, s) for s in scope["read"]] + [_real(config)]
    write = [_in(w, s) for s in scope["write"]] + [_real(tmp), _real(config)]
    home_r = _real(home if home is not None else os.path.expanduser("~"))
    for path in read + write:
        # A grant of HOME or above it would hand over the owner's credentials.
        if home_r == path or home_r.startswith(path.rstrip("/") + "/"):
            raise LayerRefused("sandbox.fs: a layer-2 grant would cover the owner's HOME; refused")
    return {"read": list(dict.fromkeys(read)), "write": list(dict.fromkeys(write)),
            "devices": [d for d in DEVICES if os.path.exists(d)]}


LOGIN_ENV = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def wrap(cmd: list[str], layer: str, *, ws, tmp, scope, home, state, deny=(), runtime=None,
         env=None, launch_fd: int | None = None) -> tuple[list[str], dict[str, str]]:
    """``cmd`` inside the host's OS layer, and the environment it adds. The CLI runs on a fresh config dir of its
    own (CLAUDE_CONFIG_DIR, under ``state``), never the owner's ~/.claude; with a config dir of its own
    it finds no stored login, so the run needs a login variable, or it is refused by name. The rules go by a 0600
    file under ``state``, a dir outside the run tree. With ``launch_fd``, the layer's last step reports on that fd
    whether it reached the CLI (ritma.launch_exec): the trusted signal bench charges by."""
    if env is not None and not any(env.get(n) for n in LOGIN_ENV):
        raise LayerRefused("sandbox.fs: the OS layer runs claude on its own config dir, so it needs "
                           "CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) or ANTHROPIC_API_KEY; refused")
    config = os.path.join(str(state), "claude-config")
    os.mkdir(config, 0o700)
    return _layer_argv(cmd, layer, ws=ws, tmp=tmp, scope=scope, home=home, state=state, config=config, deny=deny,
                       runtime=runtime, launch_fd=launch_fd), {"CLAUDE_CONFIG_DIR": config}


# The task check imports the agent's edited files, so it runs that code: it gets the run's walls.
# Reads and writes: the check dir and its own temp dir; nothing of the owner's HOME.
CHECK_SCOPE = {"read": ["."], "write": ["."]}


def wrap_check(cmd: list[str], layer: str, *, ws, tmp, state, deny=(), runtime=None, home=None) -> list[str]:
    """The task check ``cmd`` inside the host's OS layer: writes only to the check dir ``ws`` and ``tmp`` (its HOME,
    TMPDIR and report), the owner's credential paths and each ``deny`` path out of reach. It runs no CLI and needs no
    login; the layer's config dir is an empty dir under ``state``, a dir outside both."""
    config = os.path.join(str(state), "check-config")
    os.mkdir(config, 0o700)
    return _layer_argv(cmd, layer, ws=ws, tmp=tmp, scope=CHECK_SCOPE,
                       home=home if home is not None else os.path.expanduser("~"), state=state, config=config,
                       deny=deny, runtime=runtime)


def _layer_argv(cmd, layer, *, ws, tmp, scope, home, state, config, deny, runtime, launch_fd=None) -> list[str]:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if layer == "seatbelt":
        path = os.path.join(str(state), "layer2.sb")
        text = seatbelt_profile(ws=ws, tmp=tmp, scope=scope, home=home, config=config, deny=deny)
        argv = [SANDBOX_EXEC, "-f", path]
        if launch_fd is not None:  # sandbox-exec is not ours: a step of ours inside it reports the CLI's exec
            argv += [sys.executable, "-I", "-c",
                     f"import sys; sys.path.insert(0, {here!r}); from ritma.launch_exec import main; main()",
                     str(launch_fd), "--"]
    elif layer == "landlock":
        path = os.path.join(str(state), "layer2.json")
        text = json.dumps(landlock_rules(ws=ws, tmp=tmp, scope=scope, config=config, home=home, runtime=runtime))
        argv = [sys.executable, "-I", "-c",
                f"import sys; sys.path.insert(0, {here!r}); from ritma.landlock_exec import main; main()", path,
                *(["--launch-fd", str(launch_fd)] if launch_fd is not None else []), "--"]
    else:
        raise LayerRefused(f"sandbox.fs: unknown OS layer {layer!r}; refused")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    return argv + list(cmd)


def launch_refusal(config: dict) -> str | None:
    """Why bench must not launch this config, or None. Refuses a restricting sandbox.fs that no layer enforces: one
    listed under not_compiled that the build did not mark compiled (config["sandbox"]["fs"]), and a compiled one
    where no OS layer is available: with Bash in the session, or with file tools only, since the task check runs
    the agent's edited files."""
    marked = config.get("sandbox") if isinstance(config.get("sandbox"), dict) else {}
    compiled = marked.get("fs")
    for path in (config.get("not_compiled") or {}):
        if (path == "sandbox.fs" or path.startswith("sandbox.fs.")) and compiled is None:
            return f"sandbox.fs: not enforced on {config.get('target')}; refused"
    # Recomputed from what the run will have, never trusted from the stored mark.
    needs = os_layer_causes(list(config.get("tools") or []), config.get("mcp_servers"), compiled) \
        if isinstance(compiled, dict) and "read" in compiled else marked.get("needs_os_layer")
    if compiled is not None and not needs and restricting(compiled):
        # Even with file tools only: the task check imports the agent's edited files, and only the OS layer
        # confines it.
        needs = ["the task check, which runs the agent's edited files,"]
    if compiled is not None and needs:
        layer, why = os_layer()
        if layer is None:
            name = {"linux": "linux", "darwin": "macos"}.get(sys.platform, sys.platform)
            causes = needs if isinstance(needs, list) else ["bash in the session"]
            return f"sandbox.fs: {' and '.join(causes)} needs an OS layer, and there is none on {name} ({why}); refused"
    return None


def warnings(config: dict) -> list[str]:
    """One line each for a listed sandbox entry that restricts and is not enforced but does not refuse (only fs refuses)."""
    from ritma.build import unrestricting
    return [f"warning: {path}={value!r} is not enforced on {config.get('target')}; the run is not limited by it"
            for path, value in sorted((config.get("not_compiled") or {}).items())
            if path in ("sandbox.network", "sandbox.tier", "sandbox.hosts") and not unrestricting(path, value)]
