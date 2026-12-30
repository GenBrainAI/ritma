"""The data-only ``cursor`` build target: a manifest becomes a run config for ``cursor-agent -p``.

Checked against cursor-agent 2026.09.26 (docs/cursor-target.md has the evidence and the mapping table).
cursor-agent takes no system prompt or permission flags: the runtime (``ritma.runtimes``) writes the config's
data into files it reads, ``cli-config.json`` in a fresh ``CURSOR_CONFIG_DIR`` (so the host's config stays
out), and ``.cursor/rules/ritma.mdc`` and ``.cursor/mcp.json`` in the run's workspace. What it compiles:

- ``model.route`` -> ``model`` (``--model``); only the ``cursor`` adapter builds. Effort is part of a Cursor
  model id (``-low``, ``-high``), so ``model.effort`` is listed.
- ``prompt.system`` and ``prompt.guardrails`` -> ``system_prompt``: an always-applied rule file.
- ``tools`` -> ``permissions``: ``allow`` holds each kept tool's registry ``cursor`` token and ``Mcp(<id>:*)``
  per MCP server, ``deny`` the token of every gate the session does not keep. One ``Read`` permission gates
  read_file, list_dir, grep and glob, and one ``Write`` permission gates write_file and edit_file, so a session
  that keeps part of a group is refused. ``tools[].mcp`` -> ``mcp_servers`` (``.cursor/mcp.json``).
- ``sandbox.approval: never`` -> ``approval_mode: allowlist`` (headless, what is not allowed is rejected).
- ``sandbox.tier`` -> ``sandbox`` (``--sandbox``): ``workspace_write`` enabled, ``full`` disabled; ``read_only``
  only for a session that cannot write (no bash, no write tools), since Cursor's own read-only sandbox type
  was not verified.
- ``pre_tool`` ``deny`` hooks remove a tool, which then joins ``deny``.
- ``planner.mode: plan_mode`` -> ``mode: plan`` (``--mode plan``).
- ``sandbox.network`` is always listed with its value. The sandbox leaves the network open (a sandboxed
  curl got 200), so ``open`` is what runs and restricts nothing; ``none`` and ``allowlist`` are not enforced.
- ``stop_rule.max_seconds`` -> ``limits.max_seconds`` (the runner's kill timer).

Every other declared field is listed under ``not_compiled`` with its value.
"""
from __future__ import annotations

from typing import Any

from ritma.errors import ValidationError
from ritma.registry import registry
from ritma.schema import COMPONENTS

CONFIG_VERSION = 1
# Registry tools that one cursor-agent permission gates together.
GROUPS = {"Read(**)": ("read_file", "list_dir", "grep", "glob"), "Write(**)": ("write_file", "edit_file")}
# Every permission gate the target sets: what the session keeps is allowed, every other gate is denied.
GATES = ("Read(**)", "Write(**)", "Shell(*)", "WebFetch(*)")
COMPILED = frozenset({"model.adapter", "model.route", "prompt.system", "prompt.guardrails", "prompt.max_chars",
                      "tools", "sandbox.tier", "sandbox.approval", "stop_rule.max_seconds", "hooks", "planner.mode"})
_SANDBOX = {"workspace_write": "enabled", "full": "disabled", "read_only": "enabled"}


def compile_cursor(full: dict[str, Any], base: str | None) -> tuple[dict[str, Any], list[ValidationError]]:
    reg = registry()
    model, sandbox = full["model"], full["sandbox"]
    errors: list[ValidationError] = []
    if model["adapter"] != "cursor":
        errors.append(ValidationError("model.adapter", f"{model['adapter']}: --base cursor builds only the cursor adapter"))
    if sandbox["approval"] == "always":
        errors.append(ValidationError("sandbox.approval", "always: cursor-agent -p runs allowlisted tools without asking"))

    from ritma.registry import mcp_confinement
    errors += mcp_confinement(full, reg)
    tool_ids = [t["id"] for t in full["tools"] if "id" in t]
    mcp_ids = list(dict.fromkeys(t["mcp"] for t in full["tools"] if "mcp" in t))
    denied_by: dict[str, int] = {}
    for i, hook in enumerate(full["hooks"]):
        if hook["on"] == "pre_tool" and hook["action"] == "deny":
            for tid in (tool_ids if hook.get("tool", "*") == "*" else [hook["tool"]]):
                denied_by.setdefault(tid, i)
    session = [t for t in tool_ids if t not in denied_by]
    for gate, members in GROUPS.items():
        kept = [m for m in members if m in session]
        if kept and len(kept) < len(members):
            hooks = sorted({denied_by[m] for m in members if m in denied_by})
            where = f"hooks[{hooks[0]}]" if hooks else "tools"
            errors.append(ValidationError(where, f"cursor-agent gates {', '.join(members)} with one {gate} permission: "
                                                 f"keep all of them or none (kept: {', '.join(kept)})"))
    if sandbox["tier"] == "read_only" and any(t in session for t in ("bash", "write_file", "edit_file")):
        errors.append(ValidationError("sandbox.tier", "read_only: builds only for a session without bash, write_file "
                                                      "and edit_file; cursor-agent's read-only sandbox was not verified"))
    if errors:
        return {}, errors

    allow = sorted({n for t in session for n in reg.cursor_tools[t]}) + [f"Mcp({m}:*)" for m in mcp_ids]
    deny = [g for g in GATES if g not in allow]
    unserved = {i for i, t in enumerate(full["tools"]) if t.get("id") in session and not reg.cursor_tools[t["id"]]}

    prompt = full["prompt"]
    system = prompt["system"]
    if prompt.get("guardrails"):
        system += "\n\nRules:\n" + "\n".join(f"- {g}" for g in prompt["guardrails"])
    limits = {"max_seconds": full["stop_rule"]["max_seconds"]} if "max_seconds" in full["stop_rule"] else {}

    return {
        "ritma": CONFIG_VERSION,
        "target": "cursor",
        "name": full["name"],
        "base": base,
        "model": model["route"],
        "system_prompt": system,
        "tools": allow,
        "permissions": {"allow": allow, "deny": deny},
        "approval_mode": "allowlist",
        "sandbox": _SANDBOX[sandbox["tier"]],
        "mode": "plan" if full["planner"]["mode"] == "plan_mode" else None,
        "mcp_servers": {m: dict(reg.cursor_mcp[m]) for m in mcp_ids},
        "limits": limits,
        "not_compiled": _not_compiled(full, unserved),
    }, []


def _not_compiled(full: dict[str, Any], unserved: set[int]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for component in COMPONENTS:
        value = full[component]
        if component == "tools":
            out.update({f"tools[{i}].guidance": t["guidance"] for i, t in enumerate(value) if "guidance" in t})
            out.update({f"tools[{i}]": value[i] for i in sorted(unserved)})
        elif component == "hooks":
            out.update({f"hooks[{i}]": h for i, h in enumerate(value) if not (h["on"] == "pre_tool" and h["action"] == "deny")})
        elif isinstance(value, dict):
            out.update({f"{component}.{k}": v for k, v in value.items() if f"{component}.{k}" not in COMPILED})
        elif isinstance(value, list):
            out.update({f"{component}[{i}]": item for i, item in enumerate(value)})
    if full["planner"]["mode"] not in ("none", "plan_mode"):
        out["planner.mode"] = full["planner"]["mode"]
    if full["sandbox"]["approval"] == "on_request":  # nobody answers in -p; what is not allowed is rejected
        out["sandbox.approval"] = "on_request"
    return dict(sorted(out.items()))
