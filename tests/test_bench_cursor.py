"""ritma bench --target cursor: the cursor-agent command line, its files and its log, with a fake only.

The fake reads the cli-config.json the runtime wrote into CURSOR_CONFIG_DIR and edits the workspace only
when Write(**) is not denied, so the known-negative (read-only tools score lower) is decided by the
compiled permissions, not by the test. No test here calls a model.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ritma import bench
from ritma.build import build
from ritma.loader import load
from ritma.runtimes import cursor_accounting, cursor_argv, cursor_prepare, runtime

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples" / "bench"

FAKE = """#!{python}
import json, os, sys
argv = sys.argv[1:]
assert argv[:3] == ["-p", "--output-format", "stream-json"], argv
home = os.environ["CURSOR_CONFIG_DIR"]
config = json.load(open(os.path.join(home, "cli-config.json")))
rule = open(os.path.join(".cursor", "rules", "ritma.mdc")).read()
log = os.environ.get("FAKE_ARGV_DIR")
if log:
    n = len(os.listdir(log))
    with open(os.path.join(log, f"{{n}}.json"), "w") as fh:
        json.dump({{"argv": argv, "config": config, "rule": rule, "home": home, "cwd": os.getcwd()}}, fh)
print(json.dumps({{"type": "system", "subtype": "init", "model": argv[argv.index("--model") + 1]}}))
word = os.environ.get("FAKE_WORD")
denied = "Write(**)" in config["permissions"]["deny"] or bool(word and word not in rule)
for path, text in json.loads(os.environ.get("FAKE_FIX", "{{}}")).items():
    result = {{"writePermissionDenied": {{"path": path}}}} if denied else {{"success": {{"path": path}}}}
    if not denied:
        with open(path, "w") as fh:
            fh.write(text)
    call = {{"call_id": "c0", "model_call_id": "m0"}}
    print(json.dumps({{"type": "tool_call", "subtype": "started", **call, "tool_call": {{"editToolCall": {{"args": {{"path": path}}}}}}}}))
    print(json.dumps({{"type": "tool_call", "subtype": "completed", **call,
                      "tool_call": {{"editToolCall": {{"args": {{"path": path}}, "result": result}}}}}}))
failed = bool(os.environ.get("FAKE_FAIL"))
print(json.dumps({{"type": "result", "subtype": "error" if failed else "success", "is_error": failed, "result": "done",
                  "usage": {{"inputTokens": 100, "outputTokens": 7, "cacheReadTokens": 40, "cacheWriteTokens": 0}}}}))
sys.exit(1 if failed else 0)
"""

MANIFEST = """\
name: {name}
base: cursor
model: {{adapter: cursor, route: gemini-3.7-flash-low}}
prompt: {{system: Fix it., guardrails: [No secrets.]}}
{body}stop_rule: {{max_seconds: 60}}
"""
READ_ONLY = ("tools: [{id: read_file}, {id: list_dir}, {id: grep}, {id: glob}]\n"
             "sandbox: {tier: read_only, network: none, approval: never}\n")


@pytest.fixture
def fake(tmp_path, monkeypatch):
    path = tmp_path / "cursor-agent"
    path.write_text(FAKE.format(python=sys.executable))
    path.chmod(0o755)
    argv_dir = tmp_path / "argv_dir"
    argv_dir.mkdir()
    monkeypatch.setenv("FAKE_ARGV_DIR", str(argv_dir))
    monkeypatch.setenv("FAKE_FIX", json.dumps({"mod.py": "def f():\n    return 2\n"}))
    return path, argv_dir


def manifest(name="capable", body=""):
    return (f"{name}.yaml", MANIFEST.format(name=name, body=body))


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
    config, errors = build(data, "cursor")
    assert not errors, errors
    return config


def flag(cmd, name):
    return cmd[cmd.index(name) + 1]


def test_runtime_is_chosen_for_cursor():
    rt = runtime("cursor")
    assert (rt.binary, rt.env, rt.argv, rt.prepare) == ("cursor-agent", "RITMA_CURSOR", cursor_argv, cursor_prepare)
    assert runtime("codex").prepare is None and runtime("claude-code").prepare is None


MCP_PLAN = ("name: m\nbase: cursor\nmodel: {adapter: cursor, route: gemini-3.7-flash-low}\nplanner: {mode: plan_mode}\n"
            "tools: [{id: read_file}, {id: list_dir}, {id: grep}, {id: glob}, {mcp: github}]\n")


def test_argv_maps_every_config_key():
    config = config_of(MCP_PLAN)
    cmd = cursor_argv(config, "do it", "/bin/cursor-agent")
    assert cmd[:4] == ["/bin/cursor-agent", "-p", "--output-format", "stream-json"] and cmd[-2:] == ["--", "do it"]
    assert flag(cmd, "--model") == "gemini-3.7-flash-low" and flag(cmd, "--sandbox") == "enabled"
    assert flag(cmd, "--mode") == "plan" and "--approve-mcps" in cmd and "--trust" in cmd
    # known negative: no plan mode and no MCP server pass neither flag, and nothing in argv carries a permission or bypasses
    # one: the whole command is exactly this (permissions live in the cli-config.json cursor_prepare writes).
    plain = cursor_argv(config_of(manifest()[1]), "q", "cursor-agent")
    assert plain == ["cursor-agent", "-p", "--output-format", "stream-json", "--model", "gemini-3.7-flash-low",
                     "--trust", "--sandbox", "enabled", "--", "q"]


def test_prepare_writes_the_config_dir_rule_and_mcp_files(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    config = config_of(MCP_PLAN)
    env = cursor_prepare(config, ws)
    home = Path(env["CURSOR_CONFIG_DIR"])
    assert home.parent == tmp_path and not str(home).startswith(str(ws))
    assert json.loads((home / "cli-config.json").read_text()) == {
        "version": 1, "permissions": config["permissions"], "approvalMode": "allowlist"}
    rule = (ws / ".cursor" / "rules" / "ritma.mdc").read_text()
    assert rule.startswith("---\n") and "alwaysApply: true\n---\n" in rule and rule.endswith(config["system_prompt"] + "\n")
    assert json.loads((ws / ".cursor" / "mcp.json").read_text()) == {"mcpServers": config["mcp_servers"]}


def test_prepare_writes_no_mcp_file_without_servers(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    cursor_prepare(config_of(manifest()[1]), ws)
    assert not (ws / ".cursor" / "mcp.json").exists()


def test_accounting_maps_usage_and_counts_tool_calls(tmp_path):
    log = tmp_path / "s.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in [
        {"type": "tool_call", "subtype": "started", "tool_call": {"shellToolCall": {}}},
        {"type": "tool_call", "subtype": "completed", "tool_call": {"shellToolCall": {}}},
        {"type": "tool_call", "subtype": "completed", "tool_call": {"editToolCall": {}}},
        {"type": "result", "subtype": "success", "is_error": False,
         "usage": {"inputTokens": 10, "outputTokens": 2, "cacheReadTokens": 3, "cacheWriteTokens": 0, "bogus": 1}},
    ]) + "\nnot json\n")
    acc = cursor_accounting(log)
    assert acc["tokens"] == {"input_tokens": 10, "output_tokens": 2, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 0}
    assert acc["items"] == {"shellToolCall": 1, "editToolCall": 1}
    assert acc["cost_usd"] is None and acc["turns"] is None and acc["is_error"] is False


def test_accounting_of_an_empty_log(tmp_path):
    log = tmp_path / "s.jsonl"
    log.write_text("")
    acc = cursor_accounting(log)
    assert acc["is_error"] is None and acc["result_events"] == 0 and acc["tokens"] == {}


def test_capable_beats_read_only(tmp_path, fake):
    cursor, argv_dir = fake
    result = bench.bench([manifest(), manifest("read-only", READ_ONLY)], tasks(tmp_path, "t1"),
                         claude=str(cursor), logs=str(tmp_path / "logs"), target="cursor")
    assert result["runtime"] == "cursor"
    capable, broken = result["results"]
    assert (capable["passed"], broken["passed"]) == (1, 0)
    row = capable["tasks"][0]
    assert row["exit_code"] == 0 and row["cost_usd"] is None and row["tokens"]["input_tokens"] == 100
    assert broken["tasks"][0]["items"] == {"editToolCall": 1}
    first = json.loads((argv_dir / "0.json").read_text())
    assert first["argv"][-1] == "-Make f return 2." and first["rule"].endswith("Fix it.\n\nRules:\n- No secrets.\n")
    assert "Write(**)" in first["config"]["permissions"]["allow"]
    second = json.loads((argv_dir / "1.json").read_text())
    assert {"Write(**)", "Shell(*)"} <= set(second["config"]["permissions"]["deny"])
    # The config dir is per run and outside the workspace, never the host's ~/.cursor.
    assert first["home"] != second["home"] and not first["home"].startswith(first["cwd"])
    assert Path(first["cwd"]).resolve() != (tmp_path / "fixtures" / "t1").resolve()


def test_a_failed_result_is_a_failed_row(tmp_path, fake, monkeypatch):
    cursor, _ = fake
    monkeypatch.setenv("FAKE_FAIL", "1")
    row = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(cursor), logs=str(tmp_path / "logs"),
                      target="cursor")["results"][0]["tasks"][0]
    assert row["is_error"] is True and row["exit_code"] == 1


def test_a_codex_manifest_is_refused_by_the_cursor_bench(tmp_path, fake):
    cursor, argv_dir = fake
    with pytest.raises(ValueError, match="base: codex: not supported by --base"):
        bench.bench([("c.yaml", "name: c\nbase: codex\n")], tasks(tmp_path, "t1"), claude=str(cursor),
                    logs=str(tmp_path / "logs"), target="cursor")
    assert list(argv_dir.iterdir()) == []


def test_cli_bench_target_cursor_uses_ritma_cursor(tmp_path, fake):
    cursor, _ = fake
    paths = []
    for name, text in (manifest(), manifest("read-only", READ_ONLY)):
        (tmp_path / name).write_text(text)
        paths.append(str(tmp_path / name))
    out = tmp_path / "result.json"
    proc = subprocess.run([sys.executable, "-m", "ritma", "bench", *paths, "--target", "cursor", "--tasks",
                           tasks(tmp_path, "t1"), "--logs", str(tmp_path / "logs"), "-o", str(out)],
                          capture_output=True, text=True, cwd=ROOT, env={**os.environ, "RITMA_CURSOR": str(cursor)})
    assert proc.returncode == 0, proc.stderr
    result = json.loads(out.read_text())
    assert result["runtime"] == "cursor" and [r["passed"] for r in result["results"]] == [1, 0]


def test_cursor_example_manifests_build_and_differ_in_writes_and_shell():
    capable = config_of((EXAMPLES / "cursor-capable.yaml").read_text())
    broken = config_of((EXAMPLES / "cursor-broken.yaml").read_text())
    assert capable["permissions"]["allow"] == ["Read(**)", "Shell(*)", "Write(**)"]
    assert broken["permissions"] == {"allow": ["Read(**)"], "deny": ["Write(**)", "Shell(*)", "WebFetch(*)"]}
    assert capable["model"] == broken["model"] and capable["system_prompt"] == broken["system_prompt"]
