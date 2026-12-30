"""The vetted registry (``registry.yaml``) and the base harnesses it names."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from ritma.loader import load

PACKAGE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Registry:
    bases: dict[str, dict[str, Any]]
    adapters: frozenset[str]
    tools: frozenset[str]
    mcp_servers: frozenset[str]
    skills: frozenset[str]
    # How the claude-code adapter exposes each id: Claude Code tool names, MCP config entries.
    claude_code_tools: dict[str, tuple[str, ...]]
    claude_code_mcp: dict[str, dict[str, Any]]
    # How the codex target exposes each id: the Codex tools that serve it, `[mcp_servers.<id>]` tables.
    codex_tools: dict[str, tuple[str, ...]]
    codex_mcp: dict[str, dict[str, Any]]
    # How the cursor target exposes each id: cursor-agent permission tokens, .cursor/mcp.json entries.
    cursor_tools: dict[str, tuple[str, ...]]
    cursor_mcp: dict[str, dict[str, Any]]
    # MCP servers the registry marks read-only and local (`read_only_local: true`): the only ones a read_only or
    # network-none codex or cursor session may use, since a server's own I/O runs outside the CLI's sandbox.
    mcp_read_only_local: frozenset[str] = frozenset()

    def base_path(self, base: str) -> Path:
        return PACKAGE / self.bases[base]["file"]


@lru_cache(maxsize=1)
def registry() -> Registry:
    data, errors = load((PACKAGE / "registry.yaml").read_text(encoding="utf-8"))
    if errors:  # pragma: no cover - the shipped registry is tested
        raise ValueError("registry.yaml: " + "; ".join(map(str, errors)))
    return Registry(
        bases=dict(data["bases"]),
        adapters=frozenset(data["adapters"]),
        tools=frozenset(data["tools"]),
        mcp_servers=frozenset(data["mcp_servers"]),
        skills=frozenset(data["skills"]),
        claude_code_tools={k: tuple(v["claude_code"]) for k, v in data["tools"].items()},
        claude_code_mcp={k: dict(v["claude_code"]) for k, v in data["mcp_servers"].items()},
        codex_tools={k: tuple(v["codex"]) for k, v in data["tools"].items()},
        codex_mcp={k: dict(v["codex"]) for k, v in data["mcp_servers"].items()},
        cursor_tools={k: tuple(v["cursor"]) for k, v in data["tools"].items()},
        cursor_mcp={k: dict(v["cursor"]) for k, v in data["mcp_servers"].items()},
        mcp_read_only_local=frozenset(k for k, v in data["mcp_servers"].items() if v.get("read_only_local") is True),
    )


def mcp_confinement(full: dict, reg) -> list:
    """Errors for MCP servers a read_only, network-none or network-allowlist sandbox cannot hold: a server's own I/O runs outside the
    CLI's sandbox. A registry server marked read_only_local is the exception."""
    from ritma.errors import ValidationError
    sandbox = full["sandbox"]
    if sandbox["tier"] != "read_only" and sandbox["network"] not in ("none", "allowlist"):
        return []
    why = "tier read_only" if sandbox["tier"] == "read_only" else f"network {sandbox['network']}"
    return [ValidationError(f"tools[{i}].mcp", f"{t['mcp']}: an MCP server runs outside the sandbox, so it cannot "
                                                f"join a {why} session (not marked read_only_local in the registry)")
            for i, t in enumerate(full["tools"]) if "mcp" in t and t["mcp"] not in reg.mcp_read_only_local]
