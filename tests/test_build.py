"""Tests for ritma build: a manifest compiles to a claude-code run config."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ritma.build import TARGET_BASES, build
from ritma.loader import load
from ritma.registry import registry

ROOT = Path(__file__).resolve().parent.parent

EDITOR = """\
name: editor
base: claude-code
prompt:
  system: You edit files in the work dir when asked.
tools:
  - {id: read_file}
  - {id: edit_file}
  - {id: write_file}
hooks: []
subagents: []
sandbox: {tier: workspace_write, network: none, approval: never}
stop_rule: {max_steps: 4, max_seconds: 120}
"""
# The same manifest with only its tools changed: no way to change a file.
NO_EDIT = EDITOR.replace("name: editor", "name: no-edit").replace("  - {id: edit_file}\n  - {id: write_file}\n", "")


def built(text: str, target: str = "claude-code"):
    data, errors = load(text)
    assert errors == []
    config, errors = build(data, target)
    return config, [str(e) for e in errors]


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "ritma", *args], capture_output=True, text=True, cwd=ROOT)


def test_every_registry_entry_says_how_claude_code_exposes_it():
    reg = registry()
    assert set(reg.claude_code_tools) == reg.tools
    assert all(reg.claude_code_tools[t] for t in reg.tools)
    assert set(reg.claude_code_mcp) == reg.mcp_servers
    assert all(entry.get("type") in ("http", "stdio") for entry in reg.claude_code_mcp.values())


# Recorded from a real run: the tools Claude Code 2.1.318 offered (init event) for the tools it was given.
INIT = json.loads((ROOT / "tests" / "data" / "claude-code-2.1.318-init.json").read_text())
# Built-in names the recorded run did not offer; each must be named here, with why it stays.
NOT_OFFERED = {"WebFetch": "a 2.1.318 built-in (web_fetch's only name), not offered in the recorded run"}


def test_every_registry_claude_code_name_was_offered_by_the_recorded_claude_code():
    offered = set(INIT["init_tools"]) | {"Agent"}  # init lists the Agent tool as Task, its pre-2.1 name
    names = {n for tid in registry().tools for n in registry().claude_code_tools[tid]}
    assert names - offered <= set(NOT_OFFERED), sorted(names - offered - set(NOT_OFFERED))
    # Every tool the run offered, but the Agent tool, is reachable from a registry id.
    assert set(INIT["init_tools"]) - {"Task"} <= names


def test_stale_names_are_absent_from_the_recorded_init_and_the_registry():
    # known negative: names the registry used to list; 2.1.318 dropped them from the init tool list when given them.
    for stale in ("LS", "MultiEdit", "TodoWrite"):
        assert stale in INIT["argv_tools"] and stale not in INIT["init_tools"]
        assert all(stale not in registry().claude_code_tools[t] for t in registry().tools), stale


# Every example on a base the claude-code target compiles; deepseek-harness has no target yet
# (its refusal is tested in test_deepseek_base.py).
@pytest.mark.parametrize("path", [p for p in sorted((ROOT / "examples").glob("*.yaml"))
                                  if yaml.safe_load(p.read_text())["base"] in TARGET_BASES["claude-code"]],
                         ids=lambda p: p.name)
def test_every_example_builds(path):
    config, errors = built(path.read_text())
    assert errors == []
    assert config["ritma"] == 1 and config["target"] == "claude-code"
    assert config["name"] == yaml.safe_load(path.read_text())["name"]


def test_editor_and_no_edit_differ_only_in_tools():
    editor, e1 = built(EDITOR)
    no_edit, e2 = built(NO_EDIT)
    assert e1 == e2 == []
    assert editor["tools"] == ["Read", "Edit", "NotebookEdit", "Write"]
    assert no_edit["tools"] == ["Read"]
    assert editor["allowed_tools"] == editor["tools"] and no_edit["allowed_tools"] == ["Read"]
    same = {k: v for k, v in editor.items() if k not in ("name", "tools", "allowed_tools")}
    assert same == {k: v for k, v in no_edit.items() if k not in ("name", "tools", "allowed_tools")}
    assert editor["limits"] == {"max_turns": 4, "max_seconds": 120}
    assert editor["system_prompt"] == "You edit files in the work dir when asked."


def test_omitted_components_come_from_the_base():
    config, errors = built("name: plain\nbase: claude-code\n")
    assert errors == []
    assert config["model"] == "claude-opus-5-5"  # base model.route
    assert config["system_prompt"].startswith("You are a coding agent.")
    assert "- Never print or commit secrets." in config["system_prompt"]  # base guardrails
    assert "Bash" in config["tools"] and "TaskCreate" in config["tools"]
    assert config["limits"] == {"max_turns": 200, "max_seconds": 3600}


def test_hooks_and_approval_decide_what_runs_without_asking():
    # base claude-code: `bash` has a pre_tool ask hook, so it is offered but never pre-approved
    config, _ = built("name: plain\nbase: claude-code\n")
    assert "Bash" in config["tools"] and "Bash" not in config["allowed_tools"]
    assert "Read" in config["allowed_tools"]
    # a deny hook removes the tool and disallows it
    config, _ = built(EDITOR.replace("hooks: []", "hooks:\n  - {on: pre_tool, tool: edit_file, action: deny}"))
    assert "Edit" not in config["tools"] and "Edit" in config["disallowed_tools"]
    assert "Write" in config["tools"]
    # approval: always pre-approves nothing
    config, _ = built(EDITOR.replace("approval: never", "approval: always"))
    assert config["tools"] and config["allowed_tools"] == []
    # a post_tool hook changes nothing
    config, _ = built(EDITOR.replace("hooks: []", "hooks:\n  - {on: post_tool, tool: '*', action: deny}"))
    assert config["tools"] == built(EDITOR)[0]["tools"]


def test_mcp_tool_maps_to_its_vetted_config_entry():
    config, errors = built("name: gh\nbase: minimal\ntools:\n  - {mcp: github}\n")
    assert errors == []
    assert config["mcp_servers"] == {"github": registry().claude_code_mcp["github"]}
    assert config["tools"] == [] and config["allowed_tools"] == ["mcp__github"]


def test_budget_becomes_a_limit():
    config, _ = built("name: b\nbase: minimal\nmodel: {adapter: anthropic, route: claude-haiku-4-5, budget: {max_usd: 0.5}}\n")
    assert config["model"] == "claude-haiku-4-5"
    assert config["limits"] == {"max_turns": 1, "max_budget_usd": 0.5}


def test_non_anthropic_adapter_refused_naming_field():
    config, errors = built("name: o\nbase: minimal\nmodel: {adapter: openai-compatible, route: gpt-x}\n")
    assert config is None
    assert errors[0].startswith("model.adapter: openai-compatible: --base claude-code builds only the anthropic adapter")


def test_invalid_manifest_builds_nothing_and_names_the_field():
    config, errors = built(EDITOR.replace("{id: edit_file}", "{id: edit_anything}"))
    assert config is None
    assert errors[0].startswith("tools[1].id: not in the vetted registry")


def test_unknown_target_refused():
    data, _ = load(EDITOR)
    config, errors = build(data, "opencode")
    assert config is None and str(errors[0]).startswith("--base: opencode: not a build target")


# --- the command line ---------------------------------------------------------


def test_cli_build_prints_json_config(tmp_path):
    path = tmp_path / "h.yaml"
    path.write_text(EDITOR)
    result = run_cli("build", str(path), "--base", "claude-code")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == built(EDITOR)[0]
    assert result.stderr == ""


def test_cli_build_writes_output_file(tmp_path):
    path, out = tmp_path / "h.yaml", tmp_path / "run.json"
    path.write_text(NO_EDIT)
    result = run_cli("build", str(path), "-o", str(out))
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"OK no-edit -> {out}\n"
    assert json.loads(out.read_text())["tools"] == ["Read"]


def test_cli_build_invalid_exits_1_naming_field_and_prints_no_config(tmp_path):
    path = tmp_path / "h.yaml"
    path.write_text(EDITOR.replace("max_steps: 4", "max_steps: 0"))
    result = run_cli("build", str(path))
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith("stop_rule.max_steps: must be at least 1")


def test_cli_build_code_is_refused_and_nothing_runs(tmp_path):
    sentinel = tmp_path / "sentinel"
    path = tmp_path / "h.yaml"
    path.write_text(f"name: x\nbase: minimal\nprompt:\n  system: !!python/object/apply:os.system ['touch {sentinel}']\n")
    result = run_cli("build", str(path))
    assert result.returncode == 1 and result.stdout == ""
    assert result.stderr.startswith("prompt.system: YAML tag")
    assert not sentinel.exists()


def test_cli_build_unknown_base_exits_2(tmp_path):
    path = tmp_path / "h.yaml"
    path.write_text(EDITOR)
    result = run_cli("build", str(path), "--base", "opencode")
    assert result.returncode == 2
    assert "invalid choice: 'opencode'" in result.stderr


def test_cli_build_missing_file_exits_2(tmp_path):
    result = run_cli("build", str(tmp_path / "absent.yaml"))
    assert result.returncode == 2
    assert "cannot read" in result.stderr
