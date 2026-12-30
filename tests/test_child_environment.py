"""Linux process environment controls, not filesystem or Keychain isolation."""
import importlib
import os
from pathlib import Path
import subprocess

import stat
import pytest

CANARY = "synthetic-parent-key-9187"


def module():
    return importlib.import_module("ritma.child_environment")


def test_child_sees_only_allowlist_despite_hostile_parent(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    home.chmod(0o700)  # shared scratch parents may propagate setgid
    hostile = {"DEEPSEEK_API_KEY": CANARY, "OPENAI_API_KEY": CANARY,
               "ANTHROPIC_API_KEY": CANARY, "NODE_OPTIONS": CANARY,
               "LD_PRELOAD": CANARY, "DYLD_INSERT_LIBRARIES": CANARY,
               "SSH_AUTH_SOCK": CANARY, "PATH": str(tmp_path), "DSH_HOME": CANARY,
               "HOME": str(tmp_path / "parent"), "LANG": "parent-locale"}
    for key, value in hostile.items():
        monkeypatch.setenv(key, value)
    env, errors = module().child_environment(home)
    assert not errors and set(env) == {"PATH", "HOME", "DSH_HOME", "LANG"}
    assert env["HOME"] == env["DSH_HOME"] == str(home.resolve())
    assert env["LANG"] == "C.UTF-8"
    executable, errors = module().vetted_executable("/usr/bin/env")
    assert not errors
    result = subprocess.run([str(executable)], env=env, cwd=home, capture_output=True, text=True, check=True)
    observed = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert observed == env and CANARY not in result.stdout
    assert all(os.environ[k] == v for k, v in hostile.items())


def test_same_named_cwd_executable_never_selected(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    home.chmod(0o700)  # shared scratch parents may propagate setgid
    sentinel = home / "planted-ran"
    planted = home / "env"
    planted.write_text("#!/bin/sh\ntouch planted-ran\n")
    planted.chmod(0o700)
    env, errors = module().child_environment(home)
    assert not errors
    exe, errors = module().vetted_executable("/usr/bin/env")
    assert not errors
    subprocess.run([str(exe)], env=env, cwd=home, capture_output=True, check=True)
    assert not sentinel.exists()
    assert str(home) not in env["PATH"].split(":")


@pytest.mark.parametrize("kind", ["missing", "file", "symlink", "shared", "setgid"])
def test_unusable_home_refuses(tmp_path, kind):
    home = tmp_path / "home"
    if kind == "file":
        home.write_text("not directory")
    elif kind == "symlink":
        home.symlink_to(tmp_path, target_is_directory=True)
    elif kind == "shared":
        home.mkdir(mode=0o755)
    elif kind == "setgid":
        home.mkdir(mode=0o700)
        # macOS (XNU) clears setgid on chmod when the directory's group is not one of the user's groups,
        # as under /private/tmp (group wheel). Give it the user's own group first, then prove the bit is set:
        # otherwise this case silently tests a plain 0700 home.
        os.chown(home, -1, os.getgid())
        home.chmod(0o2700)
        assert home.stat().st_mode & stat.S_ISGID, "precondition: the setgid bit did not stick"
    env, errors = module().child_environment(home)
    assert env == {} and [e.path for e in errors] == ["launcher.home"]


def test_relative_home_refuses():
    env, errors = module().child_environment(Path("relative"))
    assert env == {} and errors


def test_writable_configured_tool_directory_refuses_before_run(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    home.chmod(0o700)  # shared scratch parents may propagate setgid
    tools = tmp_path / "tools"
    tools.mkdir(mode=0o777)
    monkeypatch.setattr(module(), "TOOL_DIRS", (str(tools),))
    env, errors = module().child_environment(home)
    assert env == {} and [e.path for e in errors] == ["launcher.tools"]


@pytest.mark.parametrize("path", ["env", "/missing/env", "/usr/bin", "/usr/bin/../bin/env"])
def test_unvetted_executable_refuses(path):
    exe, errors = module().vetted_executable(path)
    assert exe is None and [e.path for e in errors] == ["launcher.executable"]


def test_user_tool_and_symlink_refuse(tmp_path):
    tool = tmp_path / "env"
    tool.write_text("not a vetted tool")
    tool.chmod(0o700)
    link = tmp_path / "link"
    link.symlink_to("/usr/bin/env")
    for path in (tool, link):
        exe, errors = module().vetted_executable(path)
        assert exe is None and errors


def test_no_credential_resolver_or_provider_settings_exist(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    home.chmod(0o700)  # shared scratch parents may propagate setgid
    env, errors = module().child_environment(home)
    assert not errors
    assert all("KEY" not in key and "TOKEN" not in key for key in env)
