"""model.effort, planner plan_mode and subagents compile to Claude Code flags.

Each mapping has a known-negative: a value the CLI cannot express stays under `not_compiled`.
"""
import yaml

from ritma.build import AGENT_TOOL, build
from ritma.loader import load
from ritma.registry import registry


def built(text):
    data, errors = load(text)
    assert not errors, errors
    config, errors = build(data)
    assert not errors, errors
    return config


def refused(text):
    config, errors = build(load(text)[0])
    assert config is None
    return [str(e) for e in errors]


# --- model.effort -> --effort --------------------------------------------------


def test_effort_compiles_and_is_not_listed():
    config = built("name: e\nbase: claude-code\n")
    assert config["effort"] == "high"
    assert "model.effort" not in config["not_compiled"]


def test_no_effort_declared_compiles_to_null():
    config = built("name: e\nbase: minimal\nmodel: {adapter: anthropic, route: claude-haiku-4-5}\n")
    assert config["effort"] is None and "model.effort" not in config["not_compiled"]


def test_effort_outside_the_manifest_levels_is_refused_naming_the_field():
    # known negative: xhigh is a CLI level the manifest does not declare; it never reaches the config.
    errors = refused("name: e\nbase: minimal\nmodel: {adapter: anthropic, route: r, effort: xhigh}\n")
    assert errors[0].startswith("model.effort: must be one of low, medium, high, max")


# --- planner.mode: plan_mode -> --permission-mode plan ---------------------------


def test_plan_mode_compiles_to_permission_mode_plan():
    config = built("name: p\nbase: claude-code\nplanner: {mode: plan_mode}\n")
    assert config["permission_mode"] == "plan"
    assert "planner.mode" not in config["not_compiled"]


def test_other_planner_modes_are_listed_not_compiled():
    # known negative: todo, goal and none have no permission mode; they are listed with their value.
    for mode in ("todo", "goal", "none"):
        config = built(f"name: p\nbase: claude-code\nplanner: {{mode: {mode}}}\n")
        assert config["permission_mode"] is None
        assert config["not_compiled"]["planner.mode"] == mode


# --- subagents -> --agents -----------------------------------------------------


def test_base_explorer_compiles_to_an_agent_with_registry_tools():
    config = built("name: s\nbase: claude-code\n")
    explorer = yaml.safe_load(registry().base_path("claude-code").read_text())["subagents"][0]
    assert config["agents"] == {"explorer": {"description": explorer["description"], "prompt": explorer["prompt"],
                                             "tools": ["Read", "Glob", "Grep"]}}
    assert config["tools"][-1] == AGENT_TOOL and AGENT_TOOL in config["allowed_tools"]
    assert not any(k.startswith("subagents") for k in config["not_compiled"])


def test_agent_without_tools_inherits_the_session_tools():
    config = built("name: s\nbase: claude-code\nsubagents:\n"
                   "  - {name: helper, provider: fresh, description: Helps., prompt: You help.}\n")
    assert config["agents"] == {"helper": {"description": "Helps.", "prompt": "You help."}}


def test_fork_external_and_promptless_agents_are_listed_not_compiled():
    # known negative: Claude Code's --agents defines only fresh agents with a system prompt.
    text = ("name: s\nbase: claude-code\nsubagents:\n"
            "  - {name: f, provider: fork, description: Fork., prompt: You fork.}\n"
            "  - {name: x, provider: external, harness: minimal, description: Ext., prompt: You run elsewhere.}\n"
            "  - {name: n, provider: fresh, description: No prompt.}\n")
    config = built(text)
    assert config["agents"] == {}
    assert AGENT_TOOL not in config["tools"] and AGENT_TOOL not in config["allowed_tools"]
    assert [config["not_compiled"][f"subagents[{i}]"]["name"] for i in range(3)] == ["f", "x", "n"]


def test_no_subagents_offers_no_agent_tool():
    config = built("name: s\nbase: claude-code\nsubagents: []\n")
    assert config["agents"] == {} and AGENT_TOOL not in config["tools"]


def test_denied_tool_is_removed_from_agent_tools_and_approval_always_preapproves_no_agent():
    text = ("name: s\nbase: claude-code\nsandbox: {tier: workspace_write, network: none, approval: always}\n"
            "hooks:\n  - {on: pre_tool, tool: grep, action: deny}\n")
    config = built(text)
    assert config["agents"]["explorer"]["tools"] == ["Read", "Glob"]
    assert AGENT_TOOL in config["tools"] and config["allowed_tools"] == []


def test_agent_tool_is_preapproved_before_mcp_entries():
    config = built("name: s\nbase: claude-code\ntools:\n  - {id: read_file}\n  - {mcp: github}\nhooks: []\n"
                   "subagents:\n  - {name: r, provider: fresh, description: Reads., prompt: You read., tools: [read_file]}\n")
    assert config["allowed_tools"] == ["Read", AGENT_TOOL, "mcp__github"]


# A subagent's tool outside the session's does not work (bench, 2.1.318: every Glob and Grep call of the
# explorer in the tools: [] runs was denied), so an agent declaring more than the session has would run
# with less than declared: it is listed instead.


def test_agent_with_a_tool_the_session_lacks_is_listed_not_compiled():
    # known negative: the base's explorer declares list_dir, grep and glob; this session has only read_file.
    config = built("name: s\nbase: claude-code\ntools:\n  - {id: read_file}\n")
    assert config["agents"] == {} and AGENT_TOOL not in config["tools"]
    assert config["not_compiled"]["subagents[0]"]["name"] == "explorer"


def test_agent_whose_tools_are_session_tools_compiles():
    config = built("name: s\nbase: claude-code\ntools:\n  - {id: read_file}\n  - {id: grep}\n"
                   "subagents:\n  - {name: r, provider: fresh, description: Reads., prompt: You read., tools: [grep]}\n")
    assert config["agents"]["r"]["tools"] == ["Grep"] and config["tools"] == ["Read", "Grep", AGENT_TOOL]
    assert "subagents[0]" not in config["not_compiled"]


def test_empty_session_tools_compile_no_agent_and_no_agent_tool():
    # known negative: `tools: []` must not keep a way to work through agents (the first bench run's leak: the
    # inherited explorer brought the Agent tool, which reached the built-in agents too).
    config = built("name: s\nbase: claude-code\ntools: []\nsubagents:\n"
                   "  - {name: h, provider: fresh, description: Helps., prompt: You help.}\n"
                   "  - {name: e, provider: fresh, description: Empty., prompt: You do nothing., tools: []}\n")
    assert config["tools"] == [] and config["allowed_tools"] == [] and config["agents"] == {}
    assert [config["not_compiled"][f"subagents[{i}]"]["name"] for i in range(2)] == ["h", "e"]


def test_all_session_tools_denied_compiles_no_agent():
    config = built("name: s\nbase: claude-code\ntools:\n  - {id: grep}\n"
                   "hooks:\n  - {on: pre_tool, tool: '*', action: deny}\n")
    assert config["tools"] == [] and config["agents"] == {}


def test_agent_prompt_that_looks_like_code_is_refused_naming_the_field():
    errors = refused("name: s\nbase: claude-code\nsubagents:\n"
                     "  - {name: a, provider: fresh, description: A., prompt: 'import os'}\n")
    assert errors[0].startswith("subagents[0].prompt: looks like code")


# --- sandbox stays listed --------------------------------------------------------


def test_the_base_declares_no_sandbox_restriction_it_cannot_enforce():
    # The claude-code base is unconfined (tier full, network open, no fs), which is what claude -p
    # runs with. Both fields are still reported, so a consumer's gate (APU) reads them instead of an absence.
    config = built("name: s\nbase: claude-code\n")
    assert {k: v for k, v in config["not_compiled"].items() if k.startswith("sandbox.")} == {
        "sandbox.tier": "full", "sandbox.network": "open"}
    assert "settings" not in config


def test_a_patch_that_restricts_the_sandbox_is_still_listed_for_the_consumers_gate():
    # Claude Code's sandbox confines Bash only; Read/Edit/Write/WebFetch run in-process. A declared tier,
    # network, fs or hosts stays under not_compiled so a consumer (APU) keeps refusing it.
    config = built("name: s\nbase: claude-code\nsandbox: {tier: workspace_write, network: allowlist, hosts: [pypi.org], "
                   "approval: on_request, fs: {read: ['.'], write: ['.']}}\n")
    for path in ("sandbox.tier", "sandbox.network", "sandbox.fs", "sandbox.hosts"):
        assert path in config["not_compiled"], path
