"""The data-only ``deepseek-harness`` build target.

It compiles a manifest into a run config whose ``profile_patch`` is a list of upstream profile-patch
entries for ``dsh --profile headless --patch``. Ids come only from PLUGIN_IDS; values are static data,
never an upstream ``!!js`` expression. Nothing here installs or runs anything. Read from the verified
archive at pin 687f282.
"""
from __future__ import annotations

import re
from typing import Any

from ritma.errors import ValidationError
from ritma.schema import COMPONENTS

# Upstream tool plugins Ritma's registry tools map to; every other tool plugin is disabled.
_FS = {"read_file": "read", "write_file": "write", "edit_file": "edit"}
_SEARCH = {"grep", "glob"}  # one plugin: both or neither
_SINGLE = {"bash": "tool-bash", "todo": "tool-todo"}
_WITH_BASH = ("subprocess", "shell-env")  # the shell's process and environment providers: on only with bash
# tool-pwsh (the Windows shell) stays off even when bash is on: bash maps to tool-bash only.
_ALWAYS_OFF = ("ptc-runtime", "workflow-ptc", "tool-workflow",  # model-written TypeScript runs here
               "tool-web", "tool-skill", "tool-subagent", "tool-subagent-fork", "tool-subagent-control",
               "tool-subagent-list-agents", "tool-goal", "tool-pwsh", "tool-jobs", "tool-plugin-manager",
               "plugin-manager", "hmr", "credentials", "authorization", "deepseek-account",
               # Launcher condition 2: reachable defaults whose tool is off are disabled too.
               "web", "web-fetch-http", "web-search-deepseek", "web-deepseek-api", "mcp-resources",
               "subagent", "subagent-spawn-in-process", "subagent-fork-in-process", "skill", "skill-filesystem")
# Launcher condition 2: defaults kept on, each with its upstream reason (file at pin 687f282).
REVIEWED_ON = {
    "remote-access": "packages/bundle/base/cordis.patch.yml:55-58 method-level access control for non-owner "
                     "peers, which the gateway requires; disabling it would remove a restriction",
    "typert-loader": "packages/typert/loader/README.md Summary: registers type reflection and schema "
                     "factories only; no model-facing capability",
}
PLUGIN_IDS = frozenset({"agent-default-model", "system-prompt", "sandbox-policy", "approval", "tool-fs",
                        "tool-fs-search", *_SINGLE.values(), *_WITH_BASH, *_ALWAYS_OFF})
_MODES = {"read_only": "read-only", "workspace_write": "workspace-write"}
_ROUTE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")  # an upstream model id; nothing a loader could evaluate

# Plugins of upstream's base profile (pin 687f282) that the patch leaves at upstream's default. Emitted in
# the config so its reader sees what was NOT set; tests/data holds the upstream id list it is checked against.
UPSTREAM_DEFAULTS = ("agent", "agent-instructions", "agent-loop", "attachment-local", "bash-sandbox", "command-compact",
                     "command-feedback", "command-goal", "commands", "compaction-basic", "config-editor",
                     "deepseek-llm-api-extensions", "fs-observation-policy", "fs-sandbox", "goal", "goal-round-driver",
                     "image-offload", "jobs", "llm", "llm-deepseek", "llm-deepseek-account", "llm-pi-ai", "llm-retry",
                     "otel", "permission", "plan-mode", "plugin-package-inventory-deepseek",
                     "pwsh-sandbox", "remote-access", "repeat-tool-reminder", "sandbox", "session",
                     "session-checkpoint-policy", "session-log-deepseek", "session-persistence-jsonl",
                     "session-projection", "session-projection-cache", "session-query-sqlite", "session-telemetry-otel",
                     "session-title", "session-title-llm", "settings", "spill-local", "spill-policy", "storage", "storage-domain", "storage-json", "timeout-policy", "timer",
                     "token-meter", "tool-result-pruner", "tool-working-directory", "tools", "typert",
                     "typert-gateway", "typert-loader", "user-questions", "working-directory")

# Manifest fields this target compiles; every other declared field is listed under not_compiled.
COMPILED = frozenset({"model.adapter", "model.route", "prompt.system", "prompt.guardrails", "prompt.max_chars",
                      "tools", "sandbox.tier", "sandbox.approval", "stop_rule.max_seconds", "hooks"})


def compile_deepseek(full: dict[str, Any]) -> tuple[dict[str, Any], list[ValidationError]]:
    errors: list[ValidationError] = []
    model, sandbox, prompt = full["model"], full["sandbox"], full["prompt"]
    if model["adapter"] != "deepseek":
        errors.append(ValidationError("model.adapter", f"{model['adapter']}: --base deepseek-harness builds only the deepseek adapter"))
    if not isinstance(model["route"], str) or not _ROUTE.match(model["route"]):
        errors.append(ValidationError("model.route", "not an upstream model id (lowercase letters, digits, . _ -; 1-64)"))
    if sandbox["network"] != "open":
        errors.append(ValidationError("sandbox.network", f"{sandbox['network']}: refused until the launcher's OS sandbox enforces it; use open"))
    if sandbox["tier"] not in _MODES:
        errors.append(ValidationError("sandbox.tier", f"{sandbox['tier']}: refused; deepseek-harness builds read_only or workspace_write"))

    ids = [t.get("id") for t in full["tools"]]
    if any("mcp" in t for t in full["tools"]):
        errors.append(ValidationError("tools", "MCP tools: no deepseek-harness mapping yet"))
    unknown = sorted(i for i in ids if i and i not in _FS and i not in _SEARCH and i not in _SINGLE)
    if unknown:
        errors.append(ValidationError("tools", f"{', '.join(unknown)}: no deepseek-harness mapping (refused, not dropped)"))
    if len(_SEARCH & set(ids)) == 1:
        errors.append(ValidationError("tools", "grep and glob are one upstream plugin: select both or neither"))
    for i, hook in enumerate(full["hooks"]):
        if hook["action"] in ("deny", "ask"):
            errors.append(ValidationError(f"hooks[{i}]", f"a {hook['on']} {hook['action']} hook cannot be enforced by this target"))
    if errors:
        return {}, errors

    system = prompt["system"]
    if prompt.get("guardrails"):
        system += "\n\nRules:\n" + "\n".join(f"- {g}" for g in prompt["guardrails"])
    if _unsafe(system):  # upstream evaluates `!!` tags and `${...}` in its own patch files
        return {}, [ValidationError("prompt.system", "starts with `!` or holds `${` or `{{`: refused, never emitted")]
    fs = {flag: tool in ids for tool, flag in _FS.items()}
    patch = [
        {"id": "agent-default-model", "config": {"provider": "deepseek-official", "model": model["route"]}},
        {"id": "system-prompt", "config": {"personaPrefix": system}},
        {"id": "sandbox-policy", "config": {"mode": _MODES[sandbox["tier"]]}},
        # Upstream `never` auto-rejects every approval ask (fail-closed); headless has no one to ask.
        {"id": "approval", "config": {"policy": "never"}},
        {"id": "tool-fs", "config": fs} if any(fs.values()) else {"id": "tool-fs", "disabled": True},
        {"id": "tool-fs-search"} if _SEARCH <= set(ids) else {"id": "tool-fs-search", "disabled": True},
        *({"id": plugin} if tool in ids else {"id": plugin, "disabled": True} for tool, plugin in _SINGLE.items()),
        *({"id": plugin} if "bash" in ids else {"id": plugin, "disabled": True} for plugin in _WITH_BASH),
        *({"id": plugin, "disabled": True} for plugin in _ALWAYS_OFF),
    ]
    limits = {"max_seconds": full["stop_rule"]["max_seconds"]} if "max_seconds" in full["stop_rule"] else {}
    bad = [e["id"] for e in patch if _unsafe(e)]
    if bad:  # pragma: no cover - every manifest-derived value is checked above; this is the last line
        return {}, [ValidationError("profile_patch", f"unsafe value in {', '.join(bad)}")]
    not_compiled = _not_compiled(full)
    errors = [ValidationError(path, "starts with `!` or holds `${` or `{{`: refused, never emitted")
              for path, value in not_compiled.items() if _unsafe(value)]
    if errors:
        return {}, errors
    return {"ritma": 1, "target": "deepseek-harness", "name": full["name"], "profile_patch": patch,
            "limits": limits, "not_compiled": not_compiled, "upstream_defaults": list(UPSTREAM_DEFAULTS)}, []


def _unsafe(value: Any) -> bool:
    if isinstance(value, str):
        # `!` opens a YAML tag (`!!js`, `!js`, `!<tag:...>`); `${...}` and `{{...}}` are evaluated upstream.
        return value.lstrip().startswith("!") or "${" in value or "{{" in value
    if isinstance(value, dict):
        return any(_unsafe(k) or _unsafe(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_unsafe(v) for v in value)
    return False


def _not_compiled(full: dict[str, Any]) -> dict[str, Any]:
    # The upstream sandbox-policy mode is compiled, but does not enforce the outer
    # OS boundary. Report the tier too so consumers can refuse an unenforced scope.
    out: dict[str, Any] = {"sandbox.tier": full["sandbox"]["tier"]}
    for component in COMPONENTS:
        value = full[component]
        if component == "tools":
            out.update({f"tools[{i}].guidance": t["guidance"] for i, t in enumerate(value) if "guidance" in t})
        elif component == "hooks":
            out.update({f"hooks[{i}]": h for i, h in enumerate(value)})  # deny/ask hooks were refused above
        elif isinstance(value, dict):
            out.update({f"{component}.{k}": v for k, v in value.items() if f"{component}.{k}" not in COMPILED})
        elif isinstance(value, list):
            out.update({f"{component}[{i}]": item for i, item in enumerate(value)})
    return dict(sorted(out.items()))
