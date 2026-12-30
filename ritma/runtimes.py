"""What ``ritma bench`` needs per build target: the CLI binary, its command line, and how its log is read.

``claude-code`` is bench's own ``claude -p`` (``ritma.bench.argv`` and ``accounting``). ``codex`` runs
``codex exec --json`` (Codex CLI 0.160): the config's values go in as ``-c key=<TOML>`` overrides, never
through the host's ``~/.codex/config.toml``, rules, plugins or MCP servers. ``cursor`` runs ``cursor-agent -p
--output-format stream-json`` (2026.09.26), which reads its permissions, rules and MCP servers from files:
``cursor_prepare`` writes them for each run, ``cli-config.json`` in a fresh ``CURSOR_CONFIG_DIR`` beside the
workspace, so the host's ``~/.cursor/cli-config.json`` stays out. A test passes a fake binary.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class Runtime:
    target: str
    binary: str  # the default binary on PATH
    env: str  # the variable that names another binary
    argv: Callable[[dict, str, str], list[str]]
    accounting: Callable[[Path], dict]
    # Writes what the CLI reads from files (beside or inside the fresh workspace); returns variables to add.
    prepare: Callable[[dict, Path], dict[str, str]] | None = None
    # The host variables this CLI may log in with; every other secret stays out of its run.
    login_env: tuple[str, ...] = ()


def runtime(target: str) -> Runtime:
    if target == "claude-code":
        from ritma import bench
        # CLAUDE_CODE_OAUTH_TOKEN is the subscription token from `claude setup-token`, the one CLAUDE_CODE_* name
        # passed: the API key if one is available, otherwise the subscription. With
        # ANTHROPIC_API_KEY also set both pass, and claude itself prefers the API key, which is the rule. Never log
        # or print a run's environment: it holds these credentials.
        return Runtime("claude-code", "claude", "RITMA_CLAUDE", bench.argv, bench.accounting,
                       login_env=("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                                  "CLAUDE_CODE_OAUTH_TOKEN"))
    if target == "codex":
        return Runtime("codex", "codex", "RITMA_CODEX", codex_argv, codex_accounting,
                       login_env=("OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_HOME"))
    if target == "cursor":
        return Runtime("cursor", "cursor-agent", "RITMA_CURSOR", cursor_argv, cursor_accounting, cursor_prepare,
                       login_env=("CURSOR_API_KEY", "CURSOR_AUTH_TOKEN", "CURSOR_DATA_DIR"))
    raise ValueError(f"{target}: bench has no runtime for this target (claude-code, codex, cursor)")


def toml_value(value: Any) -> str:
    """A TOML literal for a ``-c key=value`` override. JSON's string escapes are TOML's, bar DEL and surrogates."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    raise TypeError(f"no TOML literal for {type(value).__name__}")


def codex_argv(config: dict, prompt: str, codex: str = "codex") -> list[str]:
    """The ``codex exec`` command for a codex run config. Data in, a list of strings out; nothing runs."""
    def override(key: str, value: Any) -> list[str]:
        return ["-c", f"{key}={toml_value(value)}"]

    cmd = [codex, "exec", "--json", "--ephemeral", "--skip-git-repo-check",
           # Only the config's settings: not the host's config.toml (model, MCP servers, plugins) or exec rules.
           "--ignore-user-config", "--ignore-rules", "--strict-config",
           "-m", config["model"], "-s", config["sandbox_mode"]]
    cmd += override("approval_policy", config["approval_policy"])
    cmd += override("developer_instructions", config["system_prompt"])
    for key, value in config["config"].items():
        cmd += override(key, value)
    for server, table in config["mcp_servers"].items():
        for key, value in table.items():
            cmd += override(f"mcp_servers.{server}.{key}", value)
    for feature in config["disabled_features"]:
        cmd += ["--disable", feature]
    return cmd + ["--", prompt]


CODEX_TOKENS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
                "reasoning_output_tokens")


def codex_accounting(log: Path) -> dict:
    """Tokens and outcome over a ``codex exec --json`` log, in bench's shape.

    Codex reports tokens per ``turn.completed`` and no cost, so ``cost_usd`` is None (under a ChatGPT login a
    run is not metered in dollars). It reports no model-turn count, so ``turns`` is None too; ``items`` counts
    the log's item types (a shell call is a ``command_execution``, an apply_patch a ``file_change``).
    """
    events = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    ends = [e for e in events if e.get("type") in ("turn.completed", "turn.failed")]
    tokens: dict[str, int] = {}
    for event in ends:
        for key, value in (event.get("usage") or {}).items():
            if key in CODEX_TOKENS and isinstance(value, int) and not isinstance(value, bool):
                tokens[key] = tokens.get(key, 0) + value
    items: dict[str, int] = {}
    for event in events:
        item = event.get("item")
        if event.get("type") == "item.completed" and isinstance(item, dict) and isinstance(item.get("type"), str):
            items[item["type"]] = items.get(item["type"], 0) + 1
    return {"result_events": len(ends), "result_subtype": ends[-1]["type"] if ends else None,
            "is_error": any(e["type"] == "turn.failed" for e in ends) if ends else None,
            "turns": None, "cost_usd": None, "tokens": tokens, "session_tokens": dict(tokens), "items": items}


RULE = "---\ndescription: The Ritma manifest's system prompt and guardrails.\nalwaysApply: true\n---\n"


def cursor_prepare(config: dict, workspace: Path) -> dict[str, str]:
    """Write a cursor run config's files for one run; the config directory sits beside the workspace."""
    home = workspace.parent / "cursor-config"
    home.mkdir(exist_ok=True)
    (home / "cli-config.json").write_text(json.dumps(
        {"version": 1, "permissions": config["permissions"], "approvalMode": config["approval_mode"]}, indent=2) + "\n",
        encoding="utf-8")
    rules = workspace / ".cursor" / "rules"
    rules.mkdir(parents=True, exist_ok=True)
    (rules / "ritma.mdc").write_text(RULE + config["system_prompt"] + "\n", encoding="utf-8")
    if config["mcp_servers"]:
        (workspace / ".cursor" / "mcp.json").write_text(
            json.dumps({"mcpServers": config["mcp_servers"]}, indent=2) + "\n", encoding="utf-8")
    return {"CURSOR_CONFIG_DIR": str(home)}


def cursor_argv(config: dict, prompt: str, cursor: str = "cursor-agent") -> list[str]:
    """The ``cursor-agent -p`` command for a cursor run config (its files come from ``cursor_prepare``)."""
    cmd = [cursor, "-p", "--output-format", "stream-json", "--model", config["model"], "--trust",
           "--sandbox", config["sandbox"]]
    if config.get("mode"):
        cmd += ["--mode", config["mode"]]
    if config["mcp_servers"]:
        cmd += ["--approve-mcps"]
    return cmd + ["--", prompt]


_CURSOR_TOKENS = {"inputTokens": "input_tokens", "outputTokens": "output_tokens",
                  "cacheReadTokens": "cache_read_input_tokens", "cacheWriteTokens": "cache_creation_input_tokens"}


def cursor_accounting(log: Path) -> dict:
    """Tokens, outcome and tool calls over a ``cursor-agent`` stream-json log, in bench's shape.

    Its result event carries ``usage`` and no cost, so ``cost_usd`` is None; it reports no turn count, so
    ``turns`` is None. ``items`` counts completed tool calls by kind (``shellToolCall``, ``editToolCall``, ...).
    """
    events = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    results = [e for e in events if e.get("type") == "result"]
    tokens: dict[str, int] = {}
    for event in results:
        for key, value in (event.get("usage") or {}).items():
            if key in _CURSOR_TOKENS and isinstance(value, int) and not isinstance(value, bool):
                tokens[_CURSOR_TOKENS[key]] = tokens.get(_CURSOR_TOKENS[key], 0) + value
    items: dict[str, int] = {}
    for event in events:
        call = event.get("tool_call")
        if event.get("type") == "tool_call" and event.get("subtype") == "completed" and isinstance(call, dict):
            for kind in call:
                if kind.endswith("ToolCall"):
                    items[kind] = items.get(kind, 0) + 1
    return {"result_events": len(results), "result_subtype": results[-1].get("subtype") if results else None,
            "is_error": any(e.get("is_error") is True for e in results) if results else None,
            "turns": None, "cost_usd": None, "tokens": tokens, "session_tokens": dict(tokens), "items": items}
