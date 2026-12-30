"""The cursor build target: each mapping compiles, and each has a known-negative.

A known-negative is a value cursor-agent 2026.09.26 cannot express: it is refused naming the field, or
listed under `not_compiled` with its value. Nothing here runs cursor-agent.
"""
import json
import subprocess
import sys

import pytest

from ritma.build import TARGET_BASES, build
from ritma.cursor_target import GATES, GROUPS
from ritma.loader import load
from ritma.registry import registry

READ = "{id: read_file}, {id: list_dir}, {id: grep}, {id: glob}"
WRITE = "{id: write_file}, {id: edit_file}"


def built(text):
    data, errors = load(text)
    assert not errors, errors
    config, errors = build(data, "cursor")
    assert not errors, [str(e) for e in errors]
    return config


def refused(text):
    data, errors = load(text)
    assert not errors, errors
    config, errors = build(data, "cursor")
    assert config is None and errors
    return [str(e) for e in errors]


# --- bases --------------------------------------------------------------------


def test_the_cursor_base_builds_allowing_read_write_and_shell():
    config = built("name: c\nbase: cursor\n")
    assert config["target"] == "cursor" and config["base"] == "cursor"
    assert config["permissions"] == {"allow": ["Read(**)", "Shell(*)", "Write(**)"], "deny": ["WebFetch(*)"]}
    assert config["approval_mode"] == "allowlist" and config["sandbox"] == "enabled" and config["mode"] is None
    assert not any(k.startswith(("tools", "model.route", "sandbox.tier", "sandbox.approval", "planner"))
                   for k in config["not_compiled"])


def test_cursor_target_builds_only_the_cursor_base():
    assert TARGET_BASES["cursor"] == ("cursor",)
    assert refused("name: c\nbase: codex\n")[0].startswith("base: codex: not supported by --base cursor")
    config, errors = build(load("name: c\nbase: cursor\n")[0], "codex")
    assert config is None and str(errors[0]).startswith("base: cursor: not supported by --base")


# --- model and prompt ----------------------------------------------------------


def test_route_compiles_and_effort_is_listed():
    config = built("name: c\nbase: cursor\nmodel: {adapter: cursor, route: gpt-5.3-codex-low, effort: low}\n")
    assert config["model"] == "gpt-5.3-codex-low" and config["not_compiled"]["model.effort"] == "low"


def test_a_non_cursor_adapter_is_refused_naming_the_field():
    assert refused("name: c\nbase: cursor\nmodel: {adapter: openai, route: gpt-5.6-luna}\n") == [
        "model.adapter: openai: --base cursor builds only the cursor adapter"]


def test_budget_is_listed():
    config = built("name: c\nbase: cursor\nmodel: {adapter: cursor, route: m, budget: {max_usd: 1}}\n")
    assert config["not_compiled"]["model.budget"] == {"max_usd": 1}


def test_system_and_guardrails_become_the_rule_text():
    assert built("name: c\nbase: cursor\nprompt: {system: Be brief., guardrails: [No secrets.]}\n")["system_prompt"] == \
        "Be brief.\n\nRules:\n- No secrets."


def test_no_guardrails_adds_no_rules():
    assert built("name: c\nbase: cursor\nprompt: {system: Be brief.}\n")["system_prompt"] == "Be brief."


# --- tools --------------------------------------------------------------------


def test_every_registry_entry_says_how_cursor_gates_it():
    reg = registry()
    assert set(reg.cursor_tools) == reg.tools and set(reg.cursor_mcp) == reg.mcp_servers
    assert {n for t in reg.tools for n in reg.cursor_tools[t]} == set(GATES)
    for gate, members in GROUPS.items():
        assert all(reg.cursor_tools[m] == (gate,) for m in members)
    for entry in reg.cursor_mcp.values():
        assert set(entry) <= {"url", "command", "args"} and ("url" in entry) != ("command" in entry)


def test_empty_tools_deny_every_gate():
    config = built("name: c\nbase: cursor\ntools: []\n")
    assert config["permissions"] == {"allow": [], "deny": list(GATES)} and config["tools"] == []


def test_part_of_the_read_group_is_refused():
    errors = refused("name: c\nbase: cursor\ntools: [{id: read_file}, {id: bash}]\n")
    assert errors == ["tools: cursor-agent gates read_file, list_dir, grep, glob with one Read(**) permission: "
                      "keep all of them or none (kept: read_file)"]


def test_part_of_the_write_group_is_refused():
    errors = refused(f"name: c\nbase: cursor\ntools: [{READ}, {{id: write_file}}]\n")
    assert errors[0].startswith("tools: cursor-agent gates write_file, edit_file with one Write(**) permission")


def test_a_deny_that_splits_a_group_is_refused_naming_the_hook():
    errors = refused("name: c\nbase: cursor\nhooks: [{on: pre_tool, tool: grep, action: deny}]\n")
    assert errors[0].startswith("hooks[0]: cursor-agent gates read_file, list_dir, grep, glob")


def test_a_deny_on_bash_moves_shell_to_deny():
    config = built("name: c\nbase: cursor\nhooks: [{on: pre_tool, tool: bash, action: deny}]\n")
    assert "Shell(*)" in config["permissions"]["deny"] and "Shell(*)" not in config["permissions"]["allow"]
    assert "hooks[0]" not in config["not_compiled"]


def test_an_ask_hook_is_listed():
    config = built("name: c\nbase: cursor\nhooks: [{on: pre_tool, tool: bash, action: ask}]\n")
    assert config["not_compiled"]["hooks[0]"]["action"] == "ask"


def test_web_fetch_is_allowed_only_when_kept():
    config = built(f"name: c\nbase: cursor\ntools: [{READ}, {{id: web_fetch}}]\n")
    assert "WebFetch(*)" in config["permissions"]["allow"]
    assert "WebFetch(*)" in built("name: c\nbase: cursor\n")["permissions"]["deny"]


def test_todo_has_no_permission_and_is_listed():
    config = built(f"name: c\nbase: cursor\ntools: [{READ}, {{id: todo}}]\n")
    assert config["not_compiled"]["tools[4]"] == {"id": "todo"}


def test_mcp_servers_compile_to_entries_and_allows():
    config = built(f"name: c\nbase: cursor\ntools: [{READ}, {{mcp: github}}, {{mcp: filesystem}}]\n")
    assert config["mcp_servers"] == {"github": registry().cursor_mcp["github"], "filesystem": registry().cursor_mcp["filesystem"]}
    assert config["permissions"]["allow"][-2:] == ["Mcp(github:*)", "Mcp(filesystem:*)"]


def test_no_mcp_tool_compiles_no_server():
    config = built("name: c\nbase: cursor\n")
    assert config["mcp_servers"] == {} and not any(a.startswith("Mcp(") for a in config["permissions"]["allow"])


# --- sandbox ------------------------------------------------------------------


@pytest.mark.parametrize("tier,mode", [("workspace_write", "enabled"), ("full", "disabled")])
def test_tier_compiles_to_the_sandbox_flag(tier, mode):
    assert built(f"name: c\nbase: cursor\nsandbox: {{tier: {tier}, network: none, approval: never}}\n")["sandbox"] == mode


def test_read_only_builds_for_a_session_that_cannot_write():
    config = built(f"name: c\nbase: cursor\ntools: [{READ}]\nsandbox: {{tier: read_only, network: none, approval: never}}\n")
    assert config["sandbox"] == "enabled"
    assert {"Write(**)", "Shell(*)"} <= set(config["permissions"]["deny"])


def test_read_only_with_a_shell_or_write_tool_is_refused():
    errors = refused("name: c\nbase: cursor\nsandbox: {tier: read_only, network: none, approval: never}\n")
    assert errors == ["sandbox.tier: read_only: builds only for a session without bash, write_file and edit_file; "
                      "cursor-agent's read-only sandbox was not verified"]


def test_network_fs_and_hosts_are_listed():
    config = built("name: c\nbase: cursor\nsandbox: {tier: workspace_write, network: allowlist, hosts: [pypi.org], approval: never}\n")
    assert config["not_compiled"]["sandbox.network"] == "allowlist" and config["not_compiled"]["sandbox.hosts"] == ["pypi.org"]


def test_approval_never_compiles_to_the_allowlist_mode():
    assert built("name: c\nbase: cursor\n")["approval_mode"] == "allowlist"


def test_approval_on_request_is_listed_nobody_answers_in_print_mode():
    config = built("name: c\nbase: cursor\nsandbox: {tier: workspace_write, network: none, approval: on_request}\n")
    assert config["not_compiled"]["sandbox.approval"] == "on_request"


def test_approval_always_is_refused():
    assert refused("name: c\nbase: cursor\nsandbox: {tier: workspace_write, network: none, approval: always}\n") == [
        "sandbox.approval: always: cursor-agent -p runs allowlisted tools without asking"]


# --- planner, subagents, stop rule ---------------------------------------------


def test_plan_mode_compiles_to_mode_plan_and_todo_is_listed():
    assert built("name: c\nbase: cursor\nplanner: {mode: plan_mode}\n")["mode"] == "plan"
    config = built("name: c\nbase: cursor\nplanner: {mode: todo}\n")
    assert config["mode"] is None and config["not_compiled"]["planner.mode"] == "todo"


def test_subagents_are_listed():
    config = built("name: c\nbase: cursor\nsubagents: [{name: x, provider: fresh, description: d, prompt: p}]\n")
    assert config["not_compiled"]["subagents[0]"]["name"] == "x"


def test_max_seconds_compiles_and_max_steps_is_listed():
    config = built("name: c\nbase: cursor\nstop_rule: {max_steps: 9, max_seconds: 60}\n")
    assert config["limits"] == {"max_seconds": 60} and config["not_compiled"]["stop_rule.max_steps"] == 9


def test_cli_builds_the_cursor_example():
    result = subprocess.run([sys.executable, "-m", "ritma", "build", "examples/cursor-reviewer.yaml", "--base", "cursor"],
                            capture_output=True, text=True, cwd=__file__.rsplit("/tests/", 1)[0])
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["mode"] == "plan" and config["permissions"]["allow"] == ["Read(**)"]
