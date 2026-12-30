"""ritma bench --target codex: the codex exec command line and log, tested with a fake `codex` only.

The fake parses every `-c key=value` as TOML (as Codex does) and edits the workspace only when the
compiled `-s` sandbox lets it write, so the known-negative (read_only scores lower) is decided by the
compiled flags, not by the test. No test here calls a model.
"""
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from ritma import bench
from ritma.build import build
from ritma.loader import load
from ritma.runtimes import codex_accounting, codex_argv, runtime, toml_value

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples" / "bench"

FAKE = """#!{python}
import json, os, sys, tomllib
argv = sys.argv[1:]
assert argv[:2] == ["exec", "--json"], argv
log = os.environ.get("FAKE_ARGV_DIR")
overrides = {{}}
for i, a in enumerate(argv):
    if a == "-c":
        key, _, value = argv[i + 1].partition("=")
        overrides[key] = tomllib.loads("v = " + value)["v"]
if log:
    n = len(os.listdir(log))
    with open(os.path.join(log, f"{{n}}.json"), "w") as fh:
        json.dump({{"argv": argv, "overrides": overrides, "cwd": os.getcwd()}}, fh)
prompt = argv[argv.index("--") + 1]
print(json.dumps({{"type": "thread.started", "thread_id": "t"}}))
print(json.dumps({{"type": "turn.started"}}))
if os.environ.get("FAKE_FAIL"):
    print(json.dumps({{"type": "turn.failed", "error": {{"message": "boom"}}}}))
    sys.exit(1)
word = os.environ.get("FAKE_WORD")
if argv[argv.index("-s") + 1] != "read-only" and (not word or word in overrides.get("developer_instructions", "")):
    for path, text in json.loads(os.environ.get("FAKE_FIX", "{{}}")).items():
        with open(path, "w") as fh:
            fh.write(text)
print(json.dumps({{"type": "item.completed", "item": {{"id": "i0", "type": "agent_message", "text": "done"}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 100, "cached_input_tokens": 40,
                  "output_tokens": 7, "reasoning_output_tokens": 5}}}}))
"""

MANIFEST = """\
name: {name}
base: codex
model: {{adapter: openai, route: gpt-5.6-luna, effort: low}}
sandbox: {{tier: {tier}, network: none, approval: never}}
stop_rule: {{max_seconds: 60}}
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    path = tmp_path / "codex"
    path.write_text(FAKE.format(python=sys.executable))
    path.chmod(0o755)
    argv_dir = tmp_path / "argv_dir"
    argv_dir.mkdir()
    monkeypatch.setenv("FAKE_ARGV_DIR", str(argv_dir))
    monkeypatch.setenv("FAKE_FIX", json.dumps({"mod.py": "def f():\n    return 2\n"}))
    return path, argv_dir


def manifest(name="capable", tier="workspace_write"):
    return (f"{name}.yaml", MANIFEST.format(name=name, tier=tier))


def tasks(tmp_path, *ids):
    for tid in ids:
        fixture = tmp_path / "fixtures" / tid
        fixture.mkdir(parents=True)
        (fixture / "mod.py").write_text("def f():\n    return 1\n")
        (fixture / "test_mod.py").write_text("import mod\n\n\ndef test_f():\n    assert mod.f() == 2\n")
    body = "tasks:\n" + "".join(f"  - {{id: {tid}, fixture: fixtures/{tid}, prompt: '-Make f return 2.', "
                                f"check: [python, -m, pytest, -q, -p, no:cacheprovider], protect: [test_mod.py], editable: [mod.py], expect_tests: ['test_mod::test_f']}}\n" for tid in ids)
    path = tmp_path / "tasks.yaml"
    path.write_text(body)
    return str(path)


def config_of(text):
    data, errors = load(text)
    assert not errors
    config, errors = build(data, "codex")
    assert not errors, errors
    return config


def overrides(cmd):
    out = {}
    for i, a in enumerate(cmd):
        if a == "-c":
            key, _, value = cmd[i + 1].partition("=")
            out[key] = tomllib.loads("v = " + value)["v"]
    return out


def flag(cmd, name):
    return cmd[cmd.index(name) + 1]


# --- runtime selection -------------------------------------------------------------


def test_runtime_is_chosen_per_target():
    assert runtime("claude-code").argv is bench.argv and runtime("claude-code").binary == "claude"
    assert runtime("codex").argv is codex_argv and (runtime("codex").binary, runtime("codex").env) == ("codex", "RITMA_CODEX")
    with pytest.raises(ValueError, match="deepseek-harness: bench has no runtime"):
        runtime("deepseek-harness")


# --- argv: the config becomes codex exec flags -------------------------------------


def test_argv_maps_every_config_key():
    config = config_of("name: r\nbase: codex\nmodel: {adapter: openai, route: gpt-5.6-luna, effort: high}\n"
                       "tools: [{id: read_file}, {id: write_file}, {id: edit_file}, {id: bash}, {mcp: github}]\n"
                       "sandbox: {tier: workspace_write, network: open, approval: never}\n")
    cmd = codex_argv(config, "do it", "/bin/codex")
    assert cmd[:3] == ["/bin/codex", "exec", "--json"] and cmd[-2:] == ["--", "do it"]
    assert flag(cmd, "-m") == "gpt-5.6-luna" and flag(cmd, "-s") == "workspace-write"
    for isolation in ("--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--strict-config"):
        assert isolation in cmd, isolation
    o = overrides(cmd)
    assert o["approval_policy"] == "never" and o["developer_instructions"] == config["system_prompt"]
    assert o["model_reasoning_effort"] == "high" and o["web_search"] == "disabled"
    assert o["mcp_servers.github.url"] == "https://api.githubcopilot.com/mcp/"
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "--disable"] == config["disabled_features"]
    assert o["sandbox_workspace_write.network_access"] is True
    # known negative: read-only has no network flag, and a config without MCP servers passes none.
    read_only = config_of("name: r\nbase: codex\ntools: [{id: read_file}, {id: bash}]\n"
                          "sandbox: {tier: read_only, network: none, approval: never}\n")
    assert flag(codex_argv(read_only, "q"), "-s") == "read-only"
    assert "sandbox_workspace_write.network_access" not in overrides(codex_argv(read_only, "q"))
    assert not any(k.startswith("mcp_servers") for k in overrides(codex_argv(config_of(MANIFEST.format(name="n", tier="workspace_write")), "q")))


def test_argv_passes_network_and_stdio_mcp_servers():
    config = config_of("name: n\nbase: codex\ntools: [{id: write_file}, {id: bash}, {mcp: filesystem}]\n"
                       "sandbox: {tier: workspace_write, network: open, approval: on_request}\n")
    o = overrides(codex_argv(config, "q"))
    assert o["sandbox_workspace_write.network_access"] is True and o["approval_policy"] == "on-request"
    assert o["mcp_servers.filesystem.command"] == "npx"
    assert o["mcp_servers.filesystem.args"] == ["-y", "@modelcontextprotocol/server-filesystem", "."]


@pytest.mark.parametrize("text", ['say "hi"\n\tnext', "back\\slash = [x]", "ünï ✓ 😀", "del\x7fchar", "#{not} ${env}"])
def test_toml_strings_round_trip(text):
    assert tomllib.loads("v = " + toml_value(text))["v"] == text


def test_toml_refuses_what_it_cannot_write():
    with pytest.raises(TypeError):
        toml_value({"a": 1})


# --- accounting --------------------------------------------------------------------


def test_accounting_sums_turn_tokens_and_reports_no_cost(tmp_path):
    log = tmp_path / "s.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in [
        {"type": "thread.started"}, {"type": "error", "message": "Reconnecting... 1/5"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "a"}},
        {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2, "bogus": 9}},
        {"type": "turn.completed", "usage": {"input_tokens": 5, "cached_input_tokens": 3, "output_tokens": True}},
    ]) + "\nnot json\n")
    acc = codex_accounting(log)
    assert acc["tokens"] == {"input_tokens": 15, "output_tokens": 2, "cached_input_tokens": 3}
    assert acc["cost_usd"] is None and acc["turns"] is None
    assert acc["result_events"] == 2 and acc["is_error"] is False and acc["result_subtype"] == "turn.completed"
    assert acc["items"] == {"agent_message": 1}


def test_accounting_of_a_failed_and_of_an_empty_run(tmp_path):
    log = tmp_path / "s.jsonl"
    log.write_text(json.dumps({"type": "turn.failed", "error": {"message": "401"}}) + "\n")
    assert codex_accounting(log)["is_error"] is True
    log.write_text("")
    acc = codex_accounting(log)
    assert acc["is_error"] is None and acc["result_events"] == 0 and acc["tokens"] == {}


# --- bench end to end on the fake ----------------------------------------------------


def test_capable_beats_read_only(tmp_path, fake):
    codex, argv_dir = fake
    result = bench.bench([manifest(), manifest("read-only", "read_only")], tasks(tmp_path, "t1"),
                         claude=str(codex), logs=str(tmp_path / "logs"), target="codex")
    assert result["runtime"] == "codex"
    capable, broken = result["results"]
    assert (capable["passed"], broken["passed"]) == (1, 0)
    row = capable["tasks"][0]
    assert row["status"] == "ran" and row["exit_code"] == 0 and row["cost_usd"] is None
    assert row["tokens"]["input_tokens"] == 100 and row["charged_usd"] == 0
    observed = json.loads((argv_dir / "0.json").read_text())
    assert observed["argv"][-1] == "-Make f return 2." and observed["overrides"]["approval_policy"] == "never"
    assert Path(observed["cwd"]).resolve() != (tmp_path / "fixtures" / "t1").resolve()
    assert "1/1" in bench.table(result) and "0/1" in bench.table(result)


def test_a_failed_turn_is_a_failed_row(tmp_path, fake, monkeypatch):
    codex, _ = fake
    monkeypatch.setenv("FAKE_FAIL", "1")
    row = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(codex), logs=str(tmp_path / "logs"),
                      target="codex")["results"][0]["tasks"][0]
    assert row["passed"] is False and row["is_error"] is True and row["exit_code"] == 1


def test_a_claude_code_manifest_is_refused_by_the_codex_bench(tmp_path, fake):
    codex, argv_dir = fake
    with pytest.raises(ValueError, match="base: claude-code: not supported by --base"):
        bench.bench([("c.yaml", "name: c\nbase: claude-code\n")], tasks(tmp_path, "t1"), claude=str(codex),
                    logs=str(tmp_path / "logs"), target="codex")
    assert list(argv_dir.iterdir()) == []


def test_missing_codex_binary_is_an_error_row(tmp_path):
    row = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(tmp_path / "absent"),
                      logs=str(tmp_path / "logs"), target="codex")["results"][0]["tasks"][0]
    assert row["status"] == "error" and row["reason"].startswith("codex did not start")


def test_cli_bench_target_codex_uses_ritma_codex(tmp_path, fake):
    codex, _ = fake
    paths = []
    for name, text in (manifest(), manifest("read-only", "read_only")):
        (tmp_path / name).write_text(text)
        paths.append(str(tmp_path / name))
    out = tmp_path / "result.json"
    env = {**os.environ, "RITMA_CODEX": str(codex)}
    proc = subprocess.run([sys.executable, "-m", "ritma", "bench", *paths, "--target", "codex", "--tasks",
                           tasks(tmp_path, "t1"), "--logs", str(tmp_path / "logs"), "-o", str(out)],
                          capture_output=True, text=True, cwd=ROOT, env=env)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(out.read_text())
    assert result["runtime"] == "codex" and result["claude"] == str(codex)
    assert [r["passed"] for r in result["results"]] == [1, 0]


# --- the example manifests -------------------------------------------------------------


def test_codex_example_manifests_build_and_differ_only_in_the_sandbox():
    capable = config_of((EXAMPLES / "codex-capable.yaml").read_text())
    broken = config_of((EXAMPLES / "codex-broken.yaml").read_text())
    assert (capable["sandbox_mode"], broken["sandbox_mode"]) == ("workspace-write", "read-only")
    assert capable["tools"] == broken["tools"] and capable["model"] == broken["model"] == "gpt-5.6-luna"
    assert capable["system_prompt"] == broken["system_prompt"]


@pytest.mark.parametrize("target", ["codex", "cursor"])
def test_kn_bench_refuses_a_spend_cap_on_an_unmetered_target(tmp_path, fake, target):
    codex, argv_dir = fake
    (tmp_path / "m.yaml").write_text(manifest()[1])
    proc = subprocess.run([sys.executable, "-m", "ritma", "bench", str(tmp_path / "m.yaml"), "--target", target,
                           "--tasks", tasks(tmp_path, "t1"), "--max-total-usd", "3", "--bin", str(codex),
                           "--logs", str(tmp_path / "logs")], capture_output=True, text=True, cwd=ROOT)
    assert proc.returncode == 1 and f"--max-total-usd: {target} reports no cost" in proc.stderr
    assert list(argv_dir.iterdir()) == []
