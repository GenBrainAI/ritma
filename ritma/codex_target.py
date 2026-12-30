"""The data-only ``codex`` build target: a manifest becomes a run config for ``codex exec``.

Checked against Codex CLI 0.160.0 (docs/codex-target.md has the evidence and the mapping table). Codex
0.160 runs its models in code mode: whatever the features say, the model can call ``exec_command`` (the
shell) and ``apply_patch``. A target that cannot remove a tool must not pretend to, so a manifest whose
session lacks ``bash`` is refused, and so is one without ``write_file`` or ``edit_file`` unless the
``read_only`` sandbox stops apply_patch from writing. What this target compiles:

- ``model.route`` -> ``model`` (``-m``); only the ``openai`` adapter builds for codex.
- ``model.effort`` -> ``config.model_reasoning_effort`` (Codex's levels include all four of the manifest's).
- ``prompt.system`` and ``prompt.guardrails`` -> ``system_prompt`` (``-c developer_instructions=``): the
  first developer message, after Codex's own base instructions, which it does not replace.
- ``tools`` -> ``tools`` (the Codex tools on) through each registry tool's ``codex`` names, and
  ``mcp_servers`` (``-c mcp_servers.<id>.<key>=``) through each registry MCP server's ``codex`` table.
  ``web_fetch`` turns on Codex's live web search only with ``sandbox.network: open``.
- ``sandbox.tier`` -> ``sandbox_mode`` (``-s``), ``sandbox.network`` -> ``config.sandbox_workspace_write.network_access``
  (workspace-write only; on another tier no flag carries the network, so it is listed),
  ``sandbox.approval`` -> ``approval_policy`` (``-c approval_policy=``).
- ``pre_tool`` ``deny`` hooks remove a tool, which compiles only where Codex can remove it.
- ``planner.mode: none`` (Codex 0.160 has no plan tool), ``subagents: []`` (multi_agent is disabled).
- ``stop_rule.max_seconds`` -> ``limits.max_seconds`` (the runner's kill timer; Codex has no flag).

Every other declared field is listed under ``not_compiled`` with its value. Codex extras the manifest
cannot declare (image generation, apps, plugins, goals, ...) are listed in ``disabled_features``.
"""
from __future__ import annotations

from typing import Any

from ritma.errors import ValidationError
from ritma.registry import registry
from ritma.schema import COMPONENTS

CONFIG_VERSION = 1
# Codex tools that stay on whatever the config says (Codex 0.160.0, code mode), and the registry ids that
# stand for each: a session without one of those ids would get the tool anyway, so it is refused.
ALWAYS_ON = {"exec_command": ("bash",), "write_stdin": ("bash",), "apply_patch": ("write_file", "edit_file")}
# Code-mode scaffolding the model always sees; none acts on the workspace by itself.
SCAFFOLD = ("exec", "wait", "request_user_input")
# `codex features list` names, all verified to exist in 0.160.0; each turns off a capability no manifest field
# declares. The model's tool list shrank to exec_command and apply_patch with these off (docs/codex-target.md).
DISABLED_FEATURES = ("apps", "browser_use", "browser_use_external", "computer_use", "goals", "image_generation",
                     "multi_agent", "plugins", "remote_plugin", "skill_mcp_dependency_install", "skill_search",
                     "sleep_tool", "tool_suggest", "view_image")
_SANDBOX = {"read_only": "read-only", "workspace_write": "workspace-write", "full": "danger-full-access"}
_APPROVAL = {"never": "never", "on_request": "on-request"}  # Codex 0.160 refuses `untrusted` ("no longer supported")
# Manifest fields this target compiles; every other declared field is listed under not_compiled.
COMPILED = frozenset({"model.adapter", "model.route", "model.effort", "prompt.system", "prompt.guardrails",
                      "prompt.max_chars", "tools", "sandbox.tier", "sandbox.network", "sandbox.approval",
                      "stop_rule.max_seconds", "hooks", "planner.mode", "subagents"})


def compile_codex(full: dict[str, Any], base: str | None) -> tuple[dict[str, Any], list[ValidationError]]:
    reg = registry()
    model, sandbox = full["model"], full["sandbox"]
    errors: list[ValidationError] = []
    if model["adapter"] != "openai":
        errors.append(ValidationError("model.adapter", f"{model['adapter']}: --base codex builds only the openai adapter"))
    if sandbox["approval"] not in _APPROVAL:
        errors.append(ValidationError("sandbox.approval", f"{sandbox['approval']}: Codex 0.160 has no approval policy that asks before every tool"))
    if sandbox["tier"] == "full" and sandbox["network"] != "open":
        errors.append(ValidationError("sandbox.network", f"{sandbox['network']}: Codex's danger-full-access sandbox does not restrict the network; declare open or a narrower tier"))

    from ritma.registry import mcp_confinement
    errors += mcp_confinement(full, reg)
    tool_ids = [t["id"] for t in full["tools"] if "id" in t]
    mcp_ids = list(dict.fromkeys(t["mcp"] for t in full["tools"] if "mcp" in t))
    denied_by: dict[str, int] = {}  # tool id -> index of the first hook that denies it
    for i, hook in enumerate(full["hooks"]):
        if hook["on"] == "pre_tool" and hook["action"] == "deny":
            for tid in (tool_ids if hook.get("tool", "*") == "*" else [hook["tool"]]):
                denied_by.setdefault(tid, i)
    session = [t for t in tool_ids if t not in denied_by]
    for owners in dict.fromkeys(ALWAYS_ON.values()):
        if any(o in session for o in owners):
            continue
        offered = " and ".join(t for t, o in ALWAYS_ON.items() if o == owners)
        if offered == "apply_patch" and sandbox["tier"] == "read_only":
            continue  # the read-only sandbox refuses every write apply_patch could make
        hooks = sorted({denied_by[o] for o in owners if o in denied_by})
        where = f"hooks[{hooks[0]}]" if hooks else "tools"
        need = " or ".join(owners)
        extra = ", or set sandbox.tier: read_only" if offered == "apply_patch" else ""
        errors.append(ValidationError(where, f"Codex always offers {offered}; a session without {need} cannot be compiled (declare {need}{extra})"))
    if errors:
        return {}, errors

    web = "web_fetch" in session and sandbox["network"] == "open"
    tools = sorted({n for t in session for n in reg.codex_tools[t] if n != "web_search" or web}
                   | set(ALWAYS_ON))
    # A kept tool that no Codex tool serves (todo), or whose Codex tool stays off (web_fetch without open network).
    unserved = {i for i, t in enumerate(full["tools"]) if t.get("id") in session
                and (not reg.codex_tools[t["id"]] or not set(reg.codex_tools[t["id"]]) <= set(tools))}

    prompt = full["prompt"]
    system = prompt["system"]
    if prompt.get("guardrails"):
        system += "\n\nRules:\n" + "\n".join(f"- {g}" for g in prompt["guardrails"])

    config: dict[str, Any] = {"web_search": "live" if web else "disabled"}
    if "effort" in model:
        config["model_reasoning_effort"] = model["effort"]
    if sandbox["tier"] == "workspace_write":
        config["sandbox_workspace_write.network_access"] = sandbox["network"] == "open"
    limits = {"max_seconds": full["stop_rule"]["max_seconds"]} if "max_seconds" in full["stop_rule"] else {}

    return {
        "ritma": CONFIG_VERSION,
        "target": "codex",
        "name": full["name"],
        "base": base,
        "model": model["route"],
        "system_prompt": system,
        "sandbox_mode": _SANDBOX[sandbox["tier"]],
        "approval_policy": _APPROVAL[sandbox["approval"]],
        "tools": tools,
        "scaffold_tools": list(SCAFFOLD),
        "mcp_servers": {m: dict(reg.codex_mcp[m]) for m in mcp_ids},
        "config": config,
        "disabled_features": list(DISABLED_FEATURES),
        "limits": limits,
        "not_compiled": _not_compiled(full, unserved),
    }, []


def _not_compiled(full: dict[str, Any], unserved: set[int]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    sandbox = full["sandbox"]
    for component in COMPONENTS:
        value = full[component]
        if component == "tools":
            out.update({f"tools[{i}].guidance": t["guidance"] for i, t in enumerate(value) if "guidance" in t})
            out.update({f"tools[{i}]": value[i] for i in sorted(unserved)})
        elif component == "subagents":
            out.update({f"subagents[{i}]": a for i, a in enumerate(value)})  # multi_agent is disabled
        elif component == "hooks":
            out.update({f"hooks[{i}]": h for i, h in enumerate(value) if not (h["on"] == "pre_tool" and h["action"] == "deny")})
        elif isinstance(value, dict):
            for key, item in value.items():
                path = f"{component}.{key}"
                if path not in COMPILED:
                    out[path] = item
        elif isinstance(value, list):
            out.update({f"{component}[{i}]": item for i, item in enumerate(value)})
    if full["planner"]["mode"] != "none":
        out["planner.mode"] = full["planner"]["mode"]  # Codex 0.160 offers no plan tool
    # A sandbox field no flag carries on this build is listed with its value. The network is compiled only in
    # workspace-write (network_access); read-only and danger-full-access emit no network setting, so it is listed
    # there. `allowlist` compiles to no network, narrower than declared (Codex cannot allow a host list): listed.
    if sandbox["tier"] != "workspace_write" or sandbox["network"] == "allowlist":
        out["sandbox.network"] = sandbox["network"]
    return dict(sorted(out.items()))
