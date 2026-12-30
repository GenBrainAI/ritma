"""The codex build target: each mapping compiles, and each has a known-negative.

A known-negative is a value Codex 0.160 cannot express: it is refused naming the field, or listed under
`not_compiled` with its value. Nothing here runs codex.
"""
import json
import subprocess
import sys

import pytest

from ritma.build import TARGET_BASES, build
from ritma.codex_target import ALWAYS_ON, DISABLED_FEATURES
from ritma.loader import load
from ritma.registry import registry

TOOLS = "tools: [{id: read_file}, {id: write_file}, {id: edit_file}, {id: bash}]\n"


def built(text):
    data, errors = load(text)
    assert not errors, errors
    config, errors = build(data, "codex")
    assert not errors, [str(e) for e in errors]
    return config


def refused(text):
    data, errors = load(text)
    assert not errors, errors
    config, errors = build(data, "codex")
    assert config is None and errors
    return [str(e) for e in errors]


# --- bases --------------------------------------------------------------------


def test_the_codex_base_builds_with_nothing_listed_that_it_declares_as_compiled():
    config = built("name: c\nbase: codex\n")
    assert config["target"] == "codex" and config["base"] == "codex"
    assert config["tools"] == ["apply_patch", "exec_command", "write_stdin"]
    assert not any(k.startswith(("tools", "model.", "sandbox.tier", "sandbox.approval", "sandbox.network"))
                   for k in config["not_compiled"])


def test_codex_target_builds_only_the_codex_base():
    assert TARGET_BASES["codex"] == ("codex",)
    assert refused("name: c\nbase: claude-code\n")[0].startswith("base: claude-code: not supported by --base codex")


def test_claude_code_target_refuses_the_codex_base():
    config, errors = build(load("name: c\nbase: codex\n")[0], "claude-code")
    assert config is None and str(errors[0]).startswith("base: codex: not supported by --base")


# --- model --------------------------------------------------------------------


def test_route_and_effort_compile():
    config = built("name: c\nbase: codex\nmodel: {adapter: openai, route: gpt-6-luna, effort: max}\n")
    assert config["model"] == "gpt-6-luna"
    assert config["config"]["model_reasoning_effort"] == "max"


def test_no_effort_sets_no_reasoning_effort():
    config = built("name: c\nbase: codex\nmodel: {adapter: openai, route: gpt-6-luna}\n")
    assert "model_reasoning_effort" not in config["config"] and "model.effort" not in config["not_compiled"]


def test_a_non_openai_adapter_is_refused_naming_the_field():
    errors = refused("name: c\nbase: codex\nmodel: {adapter: anthropic, route: claude-haiku-4-5}\n")
    assert errors == ["model.adapter: anthropic: --base codex builds only the openai adapter"]


def test_budget_is_listed_codex_has_no_budget_flag():
    config = built("name: c\nbase: codex\nmodel: {adapter: openai, route: gpt-6-luna, budget: {max_usd: 1, max_tokens: 9}}\n")
    assert config["not_compiled"]["model.budget"] == {"max_usd": 1, "max_tokens": 9}


# --- prompt -------------------------------------------------------------------


def test_system_and_guardrails_become_developer_instructions():
    config = built("name: c\nbase: codex\nprompt: {system: Be brief., guardrails: [No secrets.]}\n")
    assert config["system_prompt"] == "Be brief.\n\nRules:\n- No secrets."


def test_no_guardrails_adds_no_rules():
    assert built("name: c\nbase: codex\nprompt: {system: Be brief.}\n")["system_prompt"] == "Be brief."


# --- tools --------------------------------------------------------------------


def test_every_registry_entry_says_how_codex_serves_it():
    reg = registry()
    assert set(reg.codex_tools) == reg.tools and set(reg.codex_mcp) == reg.mcp_servers
    names = {n for t in reg.tools for n in reg.codex_tools[t]}
    assert names <= set(ALWAYS_ON) | {"web_search"}, names
    for entry in reg.codex_mcp.values():
        assert set(entry) <= {"url", "command", "args"} and ("url" in entry) != ("command" in entry)


def test_a_session_without_bash_is_refused_codex_always_has_its_shell():
    errors = refused("name: c\nbase: codex\ntools: [{id: read_file}, {id: write_file}, {id: edit_file}]\n")
    assert errors[0].startswith("tools: Codex always offers exec_command and write_stdin; a session without bash cannot be compiled")


def test_empty_tools_are_refused_not_compiled_to_a_shell():
    errors = refused("name: c\nbase: codex\ntools: []\n")
    assert any(e.startswith("tools: Codex always offers exec_command") for e in errors)
    assert any(e.startswith("tools: Codex always offers apply_patch") for e in errors)


def test_a_deny_on_bash_is_refused_naming_the_hook():
    errors = refused("name: c\nbase: codex\n" + TOOLS + "hooks: [{on: pre_tool, tool: bash, action: deny}]\n")
    assert errors[0].startswith("hooks[0]: Codex always offers exec_command and write_stdin")


def test_a_deny_on_every_tool_is_refused():
    errors = refused("name: c\nbase: codex\n" + TOOLS + "hooks: [{on: pre_tool, tool: '*', action: deny}]\n")
    assert all(e.startswith("hooks[0]:") for e in errors) and len(errors) == 2


def test_no_write_tool_in_a_writable_sandbox_is_refused():
    errors = refused("name: c\nbase: codex\ntools: [{id: read_file}, {id: bash}]\n")
    assert errors == ["tools: Codex always offers apply_patch; a session without write_file or edit_file cannot be "
                      "compiled (declare write_file or edit_file, or set sandbox.tier: read_only)"]


def test_no_write_tool_compiles_when_the_sandbox_is_read_only():
    config = built("name: c\nbase: codex\ntools: [{id: read_file}, {id: bash}]\n"
                   "sandbox: {tier: read_only, network: none, approval: never}\n")
    assert config["sandbox_mode"] == "read-only" and "apply_patch" in config["tools"]


def test_todo_has_no_codex_tool_and_is_listed():
    config = built("name: c\nbase: codex\ntools: [{id: write_file}, {id: bash}, {id: todo}]\n")
    assert config["not_compiled"]["tools[2]"] == {"id": "todo"}
    assert "tools[0]" not in config["not_compiled"] and "tools[1]" not in config["not_compiled"]


def test_web_fetch_turns_on_live_search_only_with_open_network():
    config = built("name: c\nbase: codex\ntools: [{id: write_file}, {id: bash}, {id: web_fetch}]\n"
                   "sandbox: {tier: workspace_write, network: open, approval: never}\n")
    assert config["config"]["web_search"] == "live" and "web_search" in config["tools"]
    assert "tools[2]" not in config["not_compiled"]


def test_web_fetch_without_open_network_stays_off_and_is_listed():
    config = built("name: c\nbase: codex\ntools: [{id: write_file}, {id: bash}, {id: web_fetch}]\n")
    assert config["config"]["web_search"] == "disabled" and "web_search" not in config["tools"]
    assert config["not_compiled"]["tools[2]"] == {"id": "web_fetch"}


def test_a_deny_on_web_fetch_compiles_by_turning_search_off():
    config = built("name: c\nbase: codex\ntools: [{id: write_file}, {id: bash}, {id: web_fetch}]\n"
                   "sandbox: {tier: workspace_write, network: open, approval: never}\n"
                   "hooks: [{on: pre_tool, tool: web_fetch, action: deny}]\n")
    assert config["config"]["web_search"] == "disabled"
    assert "hooks[0]" not in config["not_compiled"] and "tools[2]" not in config["not_compiled"]


def test_an_ask_hook_is_listed_codex_cannot_ask_per_tool():
    config = built("name: c\nbase: codex\nhooks: [{on: pre_tool, tool: bash, action: ask}]\n")
    assert config["not_compiled"]["hooks[0]"] == {"on": "pre_tool", "tool": "bash", "action": "ask"}


def test_mcp_servers_compile_to_codex_tables():
    config = built("name: c\nbase: codex\ntools: [{id: write_file}, {id: bash}, {mcp: github}, {mcp: filesystem}]\n"
                   "sandbox: {tier: workspace_write, network: open, approval: never}\n")
    assert config["mcp_servers"] == {"github": registry().codex_mcp["github"],
                                     "filesystem": registry().codex_mcp["filesystem"]}


def test_no_mcp_tool_compiles_no_server():
    assert built("name: c\nbase: codex\n")["mcp_servers"] == {}


def test_extras_no_manifest_field_declares_are_disabled():
    assert built("name: c\nbase: codex\n")["disabled_features"] == list(DISABLED_FEATURES)
    assert {"multi_agent", "image_generation", "apps", "plugins"} <= set(DISABLED_FEATURES)


# --- sandbox ------------------------------------------------------------------


@pytest.mark.parametrize("tier,mode,network", [("read_only", "read-only", "none"),
                                               ("workspace_write", "workspace-write", "none"),
                                               ("full", "danger-full-access", "open")])
def test_tier_compiles_to_the_sandbox_mode(tier, mode, network):
    config = built(f"name: c\nbase: codex\nsandbox: {{tier: {tier}, network: {network}, approval: never}}\n")
    assert config["sandbox_mode"] == mode


def test_full_tier_with_a_restricted_network_is_refused():
    errors = refused("name: c\nbase: codex\nsandbox: {tier: full, network: none, approval: never}\n")
    assert errors[0].startswith("sandbox.network: none: Codex's danger-full-access sandbox does not restrict the network")


@pytest.mark.parametrize("network,access", [("none", False), ("open", True)])
def test_network_compiles_to_workspace_write_network_access(network, access):
    config = built(f"name: c\nbase: codex\nsandbox: {{tier: workspace_write, network: {network}, approval: never}}\n")
    assert config["config"]["sandbox_workspace_write.network_access"] is access
    assert "sandbox.network" not in config["not_compiled"]


def test_allowlist_is_compiled_to_no_network_and_listed_with_its_hosts():
    config = built("name: c\nbase: codex\nsandbox: {tier: workspace_write, network: allowlist, hosts: [pypi.org], approval: never}\n")
    assert config["config"]["sandbox_workspace_write.network_access"] is False
    assert config["not_compiled"]["sandbox.network"] == "allowlist"
    assert config["not_compiled"]["sandbox.hosts"] == ["pypi.org"]


def test_open_network_on_read_only_is_listed_codex_read_only_has_no_network():
    config = built("name: c\nbase: codex\nsandbox: {tier: read_only, network: open, approval: never}\n")
    assert config["not_compiled"]["sandbox.network"] == "open"
    assert "sandbox_workspace_write.network_access" not in config["config"]


def test_fs_scopes_are_listed_codex_reads_the_whole_disk():
    config = built("name: c\nbase: codex\nsandbox: {tier: workspace_write, network: none, approval: never, fs: {read: ['.']}}\n")
    assert config["not_compiled"]["sandbox.fs"] == {"read": ["."]}


@pytest.mark.parametrize("approval,policy", [("never", "never"), ("on_request", "on-request")])
def test_approval_compiles(approval, policy):
    config = built(f"name: c\nbase: codex\nsandbox: {{tier: workspace_write, network: none, approval: {approval}}}\n")
    assert config["approval_policy"] == policy


def test_approval_always_is_refused_codex_dropped_untrusted():
    errors = refused("name: c\nbase: codex\nsandbox: {tier: workspace_write, network: none, approval: always}\n")
    assert errors == ["sandbox.approval: always: Codex 0.160 has no approval policy that asks before every tool"]


# --- planner, subagents, stop rule ---------------------------------------------


def test_planner_none_compiles_and_todo_is_listed():
    assert "planner.mode" not in built("name: c\nbase: codex\n")["not_compiled"]
    assert built("name: c\nbase: codex\nplanner: {mode: todo}\n")["not_compiled"]["planner.mode"] == "todo"


def test_subagents_are_listed_multi_agent_is_off():
    config = built("name: c\nbase: codex\nsubagents: [{name: x, provider: fresh, description: d, prompt: p}]\n")
    assert config["not_compiled"]["subagents[0]"]["name"] == "x"


def test_max_seconds_compiles_and_max_steps_is_listed():
    config = built("name: c\nbase: codex\nstop_rule: {max_steps: 9, max_seconds: 60}\n")
    assert config["limits"] == {"max_seconds": 60}
    assert config["not_compiled"]["stop_rule.max_steps"] == 9


# --- the command line ---------------------------------------------------------


def test_cli_builds_the_codex_example():
    result = subprocess.run([sys.executable, "-m", "ritma", "build", "examples/codex-reviewer.yaml", "--base", "codex"],
                            capture_output=True, text=True, cwd=__file__.rsplit("/tests/", 1)[0])
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert config["sandbox_mode"] == "read-only" and config["mcp_servers"] == {}


# --- a sandbox field no flag carries is listed -----------------------------------------------------------


def test_full_open_lists_its_network_no_flag_carries_it():
    config = built("name: c\nbase: codex\nsandbox: {tier: full, network: open, approval: never}\n")
    assert config["sandbox_mode"] == "danger-full-access" and "sandbox_workspace_write.network_access" not in config["config"]
    assert {k: v for k, v in config["not_compiled"].items() if k.startswith("sandbox.")} == {"sandbox.network": "open"}


def test_workspace_write_none_lists_nothing_it_compiles_to_network_access_false():
    config = built("name: c\nbase: codex\nsandbox: {tier: workspace_write, network: none, approval: never}\n")
    assert config["config"]["sandbox_workspace_write.network_access"] is False
    assert not [k for k in config["not_compiled"] if k.startswith("sandbox.")]


def test_read_only_lists_its_network_too_no_flag_carries_it():
    config = built("name: c\nbase: codex\nsandbox: {tier: read_only, network: none, approval: never}\n")
    assert config["not_compiled"]["sandbox.network"] == "none"
