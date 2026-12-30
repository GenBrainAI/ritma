"""D7 layer 2 on Linux: restrict this process with Landlock, then exec the CLI.

``python -I -c '...main()' <rules.json> [--launch-fd N] -- <cmd...>``; with a launch fd it reports on it whether
it refused, reached the exec, or failed it (ritma.launch_exec). The rule set (fs_sandbox.landlock_rules) lists the paths to
read and to write; everything else in the handled access set is denied to the exec'd process tree, kernel-checked on
the resolved path, so Bash, subprocesses and links are covered. It fails closed: any refused Landlock call, or a
listed path that cannot be opened, exits 126 and execs nothing.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys

from ritma import launch_exec

CREATE_RULESET, ADD_RULE, RESTRICT_SELF = 444, 445, 446
VERSION = 1                       # LANDLOCK_CREATE_RULESET_VERSION
PATH_BENEATH = 1                  # LANDLOCK_RULE_PATH_BENEATH
NO_NEW_PRIVS = 38                 # PR_SET_NO_NEW_PRIVS
EXECUTE, WRITE_FILE, READ_FILE, READ_DIR = 1, 2, 4, 8
ABI1_ALL = (1 << 13) - 1          # execute .. make_sym
TRUNCATE = 1 << 14                # ABI 3
IOCTL_DEV = 1 << 15               # ABI 5: ioctls on device files
READ = EXECUTE | READ_FILE | READ_DIR
FILE_ONLY = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE | IOCTL_DEV


class _Attr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _Beneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


_LAUNCH_FD: int | None = None  # bench's launch-status pipe; None when run without one


def _refuse(why: str):
    launch_exec.report(_LAUNCH_FD, launch_exec.REFUSED, why)
    sys.stderr.write(f"ritma layer 2: {why}; nothing was started\n")
    raise SystemExit(126)


def handled_access(abi: int) -> int:
    """The rights this kernel's ABI can restrict: all of ABI 1, TRUNCATE from 3, IOCTL_DEV from 5. A right the ABI lacks is never
    asked for, since the kernel refuses an unknown one."""
    return ABI1_ALL | (TRUNCATE if abi >= 3 else 0) | (IOCTL_DEV if abi >= 5 else 0)


def grant(handled: int, kind: str, *, is_dir: bool) -> int:
    """The rights a rule grants: reads only; a write scope everything handled; a device read and write, no ioctl."""
    access = {"read": READ, "write": handled, "device": READ_FILE | WRITE_FILE}[kind]
    if not is_dir:
        access &= FILE_ONLY
    return access & handled


def run(rules: dict, cmd: list[str], *, libc=None, launch_fd: int | None = None) -> None:
    global _LAUNCH_FD
    _LAUNCH_FD = launch_fd
    libc = libc or ctypes.CDLL(None, use_errno=True)
    abi = libc.syscall(CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint32(VERSION))
    if abi < 1:
        _refuse("landlock unavailable")
    handled = handled_access(abi)
    attr = _Attr(handled)
    ruleset = libc.syscall(CREATE_RULESET, ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0))
    if ruleset < 0:
        _refuse("landlock_create_ruleset refused")
    grants = [(p, "read") for p in rules.get("read", [])] + [(p, "write") for p in rules.get("write", [])] \
        + [(p, "device") for p in rules.get("devices", [])]
    for path, kind in grants:
        try:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except OSError:
            _refuse("a listed path could not be opened")
        rule = _Beneath(grant(handled, kind, is_dir=os.path.isdir(path)), fd)
        if libc.syscall(ADD_RULE, ruleset, ctypes.c_int(PATH_BENEATH), ctypes.byref(rule), ctypes.c_uint32(0)) < 0:
            _refuse("landlock_add_rule refused")
        os.close(fd)
    if libc.prctl(NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        _refuse("no_new_privs refused")
    if libc.syscall(RESTRICT_SELF, ruleset, ctypes.c_uint32(0)) < 0:
        _refuse("landlock_restrict_self refused")
    launch_exec.exec_reporting(launch_fd, cmd)


def main(argv=None) -> None:
    global _LAUNCH_FD
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 3 and argv[1] == "--launch-fd":   # <rules.json> --launch-fd N -- <cmd...>
        try:
            _LAUNCH_FD = int(argv[2])
        except ValueError:
            _refuse("usage: <rules.json> [--launch-fd N] -- <cmd...>")
        argv = [argv[0], *argv[3:]]
    if len(argv) < 3 or argv[1] != "--":
        _refuse("usage: <rules.json> -- <cmd...>")
    try:
        with open(argv[0], encoding="utf-8") as handle:
            rules = json.load(handle)
    except (OSError, ValueError):
        _refuse("the rules file could not be read")
    if not isinstance(rules, dict):
        _refuse("the rules file is not a rule set")
    run(rules, argv[2:], launch_fd=_LAUNCH_FD)
