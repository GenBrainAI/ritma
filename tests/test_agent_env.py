"""Each CLI gets an environment allowlist: what it needs to run and log in, and no unrelated secret.

The fake claude (test_bench.FAKE) records the variable names it was started with. No model is called.
"""
import json
from pathlib import Path

import pytest

from ritma import bench
from ritma.runtimes import runtime
import test_bench_codex
import test_bench_cursor
from test_bench import fake, manifest, tasks  # noqa: F401 (fixture)

CANARIES = {"AWS_SECRET_ACCESS_KEY": "c1", "GITHUB_TOKEN": "c2", "SOME_SERVICE_API_KEY": "c3", "DATABASE_URL": "c4"}


@pytest.fixture
def canaries(monkeypatch):
    for key, value in CANARIES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OPENAI_API_KEY", "openai")
    monkeypatch.setenv("CURSOR_API_KEY", "cursor")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic")
    monkeypatch.setenv("HOME", "/home/someone")


def test_a_claude_run_never_sees_an_unrelated_secret(tmp_path, fake, canaries):
    claude, argv_dir = fake
    bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    names = set(json.loads((argv_dir / "0.json").read_text())["env"])
    assert not names & (set(CANARIES) | {"OPENAI_API_KEY", "CURSOR_API_KEY"})
    assert {"PATH", "HOME", "ANTHROPIC_API_KEY"} <= names


@pytest.mark.parametrize("target,login,foreign", [
    ("claude-code", "ANTHROPIC_API_KEY", ["OPENAI_API_KEY", "CURSOR_API_KEY"]),
    ("codex", "OPENAI_API_KEY", ["ANTHROPIC_API_KEY", "CURSOR_API_KEY"]),
    ("cursor", "CURSOR_API_KEY", ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]),
])
def test_each_cli_gets_its_own_login_and_nothing_unrelated(canaries, target, login, foreign):
    env = bench.agent_env(runtime(target))
    assert login in env and env["HOME"] == "/home/someone" and "PATH" in env
    assert not set(env) & (set(CANARIES) | set(foreign))


def test_the_enclosing_claude_session_never_reaches_a_run(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_EFFORT", "max")
    assert not [k for k in bench.agent_env(runtime("claude-code")) if k.startswith("CLAUDE")]


def test_pass_env_lets_through_only_what_it_names(monkeypatch, canaries):
    monkeypatch.setenv("RITMA_PASS_ENV", "MY_TOOL_*")
    monkeypatch.setenv("MY_TOOL_MODE", "x")
    env = bench.agent_env(runtime("codex"))
    assert env["MY_TOOL_MODE"] == "x" and not set(env) & set(CANARIES)


@pytest.mark.parametrize("target,written,named", [("claude-code", manifest, True), ("codex", test_bench_codex.manifest, False),
                                                  ("cursor", test_bench_cursor.manifest, False)])
def test_claudes_own_temp_folder_is_the_runs_tmpdir(tmp_path, monkeypatch, canaries, target, written, named):
    """Nothing is started: the environment is taken where the run would begin."""
    seen = []

    def start(cmd, **popen):
        tmp, ws = Path(popen["env"]["TMPDIR"]), Path(popen["cwd"])
        seen.append((popen["env"], tmp.is_dir() and ws != tmp and ws not in tmp.parents))
        raise OSError(0, "not started")

    monkeypatch.setattr(bench, "_start", start)
    monkeypatch.setattr(bench, "known_negative", lambda *_: None)
    monkeypatch.setenv("RITMA_PASS_ENV", "CLAUDE_CODE_TMP*")
    if named:
        monkeypatch.setenv("CLAUDE_CODE_TMPDIR", "/tmp/the-operators")   # even one that is passed on purpose gives way
    bench.bench([written()], tasks(tmp_path, "t1"), logs=str(tmp_path / "logs"), target=target)
    (env, own), = seen
    assert own and env.get("CLAUDE_CODE_TMPDIR") == (env["TMPDIR"] if named else None)
