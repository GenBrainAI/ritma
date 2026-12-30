"""``ritma build``: compile a valid manifest into the run config of a runtime.

v1 has one runtime, ``claude-code``: the run config is plain JSON data that a Claude Code
adapter (e.g. APU's) turns into ``claude -p`` flags. Nothing in it is executed by Ritma.

What the claude-code build compiles from the manifest (the base fills what a patch omits):

- ``model.route`` -> ``model`` (``--model``); only the ``anthropic`` adapter builds for claude-code.
- ``prompt.system`` and ``prompt.guardrails`` -> ``system_prompt`` (``--system-prompt``).
- ``tools`` -> ``tools`` (``--tools``, the only built-in tools the model sees) through each
  registry tool's ``claude_code`` names, and ``mcp_servers`` (``--mcp-config``) through each
  registry MCP server's ``claude_code`` entry.
- ``sandbox.approval`` and ``pre_tool`` ``hooks`` -> ``allowed_tools`` (run without asking)
  and ``disallowed_tools``: ``deny`` removes a tool, ``ask`` keeps it but never pre-approves
  it, and ``approval: always`` pre-approves nothing.
- ``stop_rule.max_steps`` -> ``limits.max_turns``, ``stop_rule.max_seconds`` ->
  ``limits.max_seconds``, ``model.budget.max_usd`` -> ``limits.max_budget_usd``.
- ``model.effort`` -> ``effort`` (``--effort``; the manifest's levels are a subset of the CLI's).
- ``planner.mode: plan_mode`` -> ``permission_mode: plan`` (``--permission-mode plan``); other modes are listed.
- every ``sandbox`` field is listed with its value, ``tier: full`` and ``network: open`` too (they restrict nothing:
  ``unrestricting`` says so); none is claimed as compiled.
- each ``subagents[i]`` with ``provider: fresh``, a ``description`` and a ``prompt`` -> ``agents``
  (``--agents``), its tools through the registry; the ``Agent`` tool that spawns them joins ``tools``.
  ``fork``, ``external``, an agent without a prompt, an agent with a tool the session lacks, and every
  agent of a session with no tools are listed.

Every other declared field is listed under ``not_compiled`` with its value: the config says what it
does not enforce, so a consumer can refuse or enforce it instead of trusting a silent drop.
"""

from __future__ import annotations

from typing import Any

from ritma.errors import ValidationError
from ritma.loader import load
from ritma.registry import registry
from ritma.schema import COMPONENTS, validate

TARGETS = ("claude-code", "deepseek-harness", "codex", "cursor")
# Manifest fields the claude-code config compiles. Every other declared field is named under
# `not_compiled` in the config, with its value, so nothing is dropped silently. `model.budget`
# compiles only max_usd; `tools` compiles all but each entry's guidance; `hooks` only pre_tool deny/ask.
# `planner.mode` compiles only plan_mode; `subagents` only fresh agents with a description and a prompt.
COMPILED = frozenset({
    "model.adapter", "model.route", "model.budget", "model.effort", "prompt.system", "prompt.guardrails",
    "prompt.max_chars", "tools", "sandbox.approval", "stop_rule.max_steps", "stop_rule.max_seconds", "hooks",
    "planner.mode", "subagents",
})
# Paths that compile only for these values; any other value is listed under `not_compiled`.
COMPILED_VALUES = {"planner.mode": frozenset({"plan_mode"})}
# Sandbox values that restrict nothing: what `claude -p` runs with. They are still listed under not_compiled
# (every sandbox field is reported on every build, so a consumer's gate never has to read an absence);
# a consumer may accept a listed sandbox entry only when ``unrestricting`` says so.
UNRESTRICTED = {"sandbox.tier": "full", "sandbox.network": "open"}


def unrestricting(path: str, value: Any) -> bool:
    """True for a listed sandbox entry that restricts nothing (tier full, network open); fs and hosts always restrict."""
    return UNRESTRICTED.get(path, object()) == value
# Claude Code's tool that spawns a subagent (`Task` before 2.1); offered only when agents compile.
AGENT_TOOL = "Agent"


def _agent_compiles(agent: dict[str, Any], session: set[str], denied: set[str]) -> bool:
    """A Claude Code agent is a fresh context with a description and a system prompt, inside the session.

    A subagent's tool outside the session's does not work: in the recorded 2.1.318 runs the explorer called
    Glob and Grep, which the session lacked, and each call was denied (not in ``--allowedTools``). So an
    agent whose declared tools are not all session tools (``session``: the tool ids the session keeps after
    ``deny``) would run with fewer tools than declared: it is listed, not compiled. A session with no tools compiles no agent, so the
    ``Agent`` tool, which also reaches Claude Code's built-in agents, never gives a tool-less session work to delegate.
    """
    if agent["provider"] != "fresh" or "description" not in agent or "prompt" not in agent or not session:
        return False
    return all(t in session for t in agent.get("tools", []) if t not in denied)


def _not_compiled(full: dict[str, Any], compiled_agents: set[int]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for component in COMPONENTS:
        value = full[component]
        if component == "tools":
            out.update({f"tools[{i}].guidance": t["guidance"] for i, t in enumerate(value) if "guidance" in t})
        elif component == "subagents":
            out.update({f"subagents[{i}]": a for i, a in enumerate(value) if i not in compiled_agents})
        elif component == "hooks":
            out.update({f"hooks[{i}]": h for i, h in enumerate(value)
                        if not (h["on"] == "pre_tool" and h["action"] in ("deny", "ask"))})
        elif isinstance(value, dict):
            for key, item in value.items():
                path = f"{component}.{key}"
                if path == "model.budget":
                    out.update({f"model.budget.{k}": v for k, v in item.items() if k != "max_usd"})
                elif path in COMPILED_VALUES and item not in COMPILED_VALUES[path]:
                    out[path] = item
                elif path not in COMPILED:
                    out[path] = item
        elif isinstance(value, list):
            out.update({f"{component}[{i}]": item for i, item in enumerate(value)})
    return dict(sorted(out.items()))
# The bases each target compiles. A registered base outside this list
# resolves but never builds for another runtime: it waits for its own reviewed target.
TARGET_BASES = {"claude-code": ("claude-code", "minimal"), "deepseek-harness": ("deepseek-harness",), "codex": ("codex",), "cursor": ("cursor",)}
CONFIG_VERSION = 1


def _with_base(data: dict[str, Any]) -> tuple[dict[str, Any], list[ValidationError]]:
    """The manifest with each omitted component taken whole from its base.

    Internal to build; printing the full manifest is ``ritma resolve`` (not this module)."""
    if "base" not in data:
        return dict(data), []
    base_text = registry().base_path(data["base"]).read_text(encoding="utf-8")
    base, errors = load(base_text)
    if not errors:
        errors = validate(base, is_base=True)
    if errors:  # pragma: no cover - the shipped bases are tested
        return {}, [ValidationError("base", f"base {data['base']} is invalid: {e}") for e in errors]
    full = {key: data[key] for key in ("name", "description") if key in data}
    for component in COMPONENTS:
        full[component] = data[component] if component in data else base[component]
    return full, []


def _unique(names: list[str]) -> list[str]:
    return list(dict.fromkeys(names))


def _claude_code(full: dict[str, Any], base: str | None) -> tuple[dict[str, Any], list[ValidationError]]:
    reg = registry()
    model = full["model"]
    if model["adapter"] != "anthropic":
        return {}, [ValidationError("model.adapter", f"{model['adapter']}: --base claude-code builds only the anthropic adapter")]

    tool_ids = [t["id"] for t in full["tools"] if "id" in t]
    mcp_ids = [t["mcp"] for t in full["tools"] if "mcp" in t]
    denied_ids: set[str] = set()
    asked_ids: set[str] = set()
    for hook in full["hooks"]:
        if hook["on"] != "pre_tool" or hook["action"] not in ("deny", "ask"):
            continue
        targets = set(tool_ids) if hook.get("tool", "*") == "*" else {hook["tool"]}
        (denied_ids if hook["action"] == "deny" else asked_ids).update(targets)

    def names(ids: list[str]) -> list[str]:
        return _unique([n for tid in ids for n in reg.claude_code_tools[tid]])

    denied = names(sorted(denied_ids))
    session = {t for t in tool_ids if t not in denied_ids}
    compiled_agents = {i for i, a in enumerate(full["subagents"]) if _agent_compiles(a, session, denied_ids)}
    # A subagent's tools omitted: it inherits the session's, as in Claude Code.
    agents = {a["name"]: {"description": a["description"], "prompt": a["prompt"],
                          **({"tools": [n for n in names(a["tools"]) if n not in denied]} if "tools" in a else {})}
              for i, a in enumerate(full["subagents"]) if i in compiled_agents}
    tools = [n for n in names([t for t in tool_ids if t not in denied_ids]) if n not in denied]
    tools += [AGENT_TOOL] if agents else []
    if full["sandbox"]["approval"] == "always":
        allowed: list[str] = []
    else:
        asked = set(names(sorted(asked_ids)))
        allowed = [n for n in tools if n not in asked] + [f"mcp__{m}" for m in _unique(mcp_ids)]

    # A restricting sandbox.fs compiles to Claude Code's path rules (layer 1), or the build refuses it by name.
    from ritma import fs_sandbox
    sandbox: dict[str, Any] = {}
    fs = full["sandbox"].get("fs")
    if fs_sandbox.restricting(fs):
        scope, errors = fs_sandbox.scopes(fs, full["sandbox"].get("tier"))
        if errors:
            return {}, errors
        allowed = fs_sandbox.layer_one(allowed, scope)
        # Path rules bind file tools only: with Bash, an MCP server or a narrow read an OS layer must hold too.
        sandbox = {"fs": scope, "needs_os_layer": fs_sandbox.os_layer_causes(tools, mcp_ids, scope)}
        # Layer 1 also denies edits under the work dir's .claude (real CLI 2.1.321: the deny holds; the CLI refuses
        # them on its own too), though no settings source is loaded.
        denied = denied + ["Edit(./.claude/**)"]
    # sandbox.fs stays listed, so a consumer that does not enforce it keeps refusing it; `sandbox.fs` in the
    # config marks it compiled for a launcher (bench) that enforces both layers.
    not_compiled = _not_compiled(full, compiled_agents)

    prompt = full["prompt"]
    system = prompt["system"]
    if prompt.get("guardrails"):
        system += "\n\nRules:\n" + "\n".join(f"- {g}" for g in prompt["guardrails"])

    stop = full["stop_rule"]
    limits: dict[str, Any] = {}
    if "max_steps" in stop:
        limits["max_turns"] = stop["max_steps"]
    if "max_seconds" in stop:
        limits["max_seconds"] = stop["max_seconds"]
    if "max_usd" in model.get("budget", {}):
        limits["max_budget_usd"] = model["budget"]["max_usd"]

    return {
        "ritma": CONFIG_VERSION,
        "target": "claude-code",
        "name": full["name"],
        "base": base,
        "model": model["route"],
        "system_prompt": system,
        "tools": tools,
        "allowed_tools": allowed,
        "disallowed_tools": denied,
        "mcp_servers": {m: dict(reg.claude_code_mcp[m]) for m in _unique(mcp_ids)},
        "limits": limits,
        "effort": model.get("effort"),
        "permission_mode": "plan" if full["planner"]["mode"] == "plan_mode" else None,
        "agents": agents,
        "sandbox": sandbox,
        "not_compiled": not_compiled,
    }, []


def build(data: Any, target: str = "claude-code") -> tuple[dict[str, Any] | None, list[ValidationError]]:
    """(run config, errors) for a parsed manifest. The config is None whenever errors is not empty."""
    if target not in TARGETS:
        return None, [ValidationError("--base", f"{target}: not a build target (v1: {', '.join(TARGETS)})")]
    errors = validate(data)
    if errors:
        return None, errors
    if "base" in data and data["base"] not in TARGET_BASES[target]:
        return None, [ValidationError("base", f"{data['base']}: not supported by --base {target}; this target builds only {', '.join(TARGET_BASES[target])}")]
    full, errors = _with_base(data)
    if errors:  # pragma: no cover
        return None, errors
    if target == "deepseek-harness":
        from ritma.deepseek_target import compile_deepseek
        config, errors = compile_deepseek(full)
    elif target == "codex":
        from ritma.codex_target import compile_codex
        config, errors = compile_codex(full, data.get("base"))
    elif target == "cursor":
        from ritma.cursor_target import compile_cursor
        config, errors = compile_cursor(full, data.get("base"))
    else:
        config, errors = _claude_code(full, data.get("base"))
    return (None, errors) if errors else (config, [])
