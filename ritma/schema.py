"""Validation of a Ritma harness manifest.

``validate(data)`` returns a list of ``ValidationError``; an empty list means valid.
Every error names the dotted field path, e.g. ``tools[2].id: not in the vetted registry``.

A manifest declares the 13 components of a harness. A user manifest names a ``base``
from the registry and declares only the components it changes; each omitted component is
inherited from the base whole. A base manifest declares all 13 and names no base.

A manifest is data only. Besides explicit YAML tags (refused by ``ritma.loader``), a key
that would carry a program (``run``, ``script``, ``command``, ...) and a string that looks
like code (``<script``, ``import os``, ``eval(``, a shebang, ...) are refused anywhere.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable

from ritma.errors import ValidationError
from ritma.registry import Registry, registry

COMPONENTS = (
    "model",
    "tools",
    "bootstrap",
    "prompt",
    "context_policy",
    "memory",
    "skills",
    "planner",
    "subagents",
    "sandbox",
    "hooks",
    "stop_rule",
    "evaluator",
)

NAME = re.compile(r"^[a-z0-9][a-z0-9._\-]*$")
SECRET_REF = re.compile(r"^secret://[A-Za-z0-9._\-]+/[A-Za-z0-9._/\-]+$")

# --- code detection ---------------------------------------------------------
CODE_KEYS = frozenset({"run", "script", "scripts", "command", "cmd", "exec", "shell", "code", "eval", "plugin", "plugins", "entrypoint"})

CODE_SHAPES: list[tuple[str, re.Pattern[str]]] = [
    ("<script> element", re.compile(r"<\s*script\b", re.IGNORECASE)),
    ("javascript: URL", re.compile(r"\bjavascript\s*:", re.IGNORECASE)),
    ("shebang", re.compile(r"^\s*#!", re.MULTILINE)),
    ("import statement", re.compile(r"^\s*(?:import\s+[\w.]+|from\s+[\w.]+\s+import\s)", re.MULTILINE)),
    ("require() call", re.compile(r"\brequire\s*\(")),
    ("eval() call", re.compile(r"\beval\s*\(")),
    ("exec() call", re.compile(r"\bexec\s*\(")),
    ("__import__", re.compile(r"__import__")),
    ("Function constructor", re.compile(r"\bnew\s+Function\s*\(")),
    ("os.system / subprocess call", re.compile(r"\b(?:os\.system|os\.popen|subprocess\.\w+)\s*\(")),
]


def code_shape(value: str) -> str | None:
    for label, pattern in CODE_SHAPES:
        if pattern.search(value):
            return label
    return None


# --- checkers ---------------------------------------------------------------
# A field spec is (required, checker). A checker gets (value, path, errors).
Checker = Callable[[Any, str, list[ValidationError]], None]


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _type(value: Any) -> str:
    return {dict: "mapping", list: "list", str: "string", type(None): "null", bool: "boolean", int: "integer", float: "number"}.get(type(value), type(value).__name__)


def _string(nonempty: bool = True) -> Checker:
    def check(value: Any, path: str, errors: list[ValidationError]) -> None:
        if not isinstance(value, str):
            errors.append(ValidationError(path, f"must be a string, got {_type(value)}"))
        elif nonempty and not value.strip():
            errors.append(ValidationError(path, "must not be empty"))

    return check


def _name(value: Any, path: str, errors: list[ValidationError]) -> None:
    if not isinstance(value, str) or not NAME.match(value):
        errors.append(ValidationError(path, "must be a lower-case name (a-z, 0-9, '.', '_', '-')"))


def _enum(*choices: str) -> Checker:
    def check(value: Any, path: str, errors: list[ValidationError]) -> None:
        if value not in choices:
            errors.append(ValidationError(path, f"must be one of {', '.join(choices)}"))

    return check


def _int(minimum: int = 1) -> Checker:
    def check(value: Any, path: str, errors: list[ValidationError]) -> None:
        if not isinstance(value, int) or isinstance(value, bool):
            errors.append(ValidationError(path, f"must be an integer, got {_type(value)}"))
        elif value < minimum:
            errors.append(ValidationError(path, f"must be at least {minimum}"))

    return check


def _fraction(value: Any, path: str, errors: list[ValidationError]) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < value <= 1:
        errors.append(ValidationError(path, "must be a number in (0, 1]"))


def _amount(value: Any, path: str, errors: list[ValidationError]) -> None:
    # NaN and Infinity are not amounts: NaN passes every comparison a cap makes, and neither is JSON.
    if (not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0
            or (isinstance(value, float) and not math.isfinite(value))):
        errors.append(ValidationError(path, "must be a positive number"))


def _secret_ref(value: Any, path: str, errors: list[ValidationError]) -> None:
    if not isinstance(value, str) or not SECRET_REF.match(value):
        errors.append(ValidationError(path, "must be a reference secret://<store>/<key>; secret values are not allowed"))


def _registry_id(kind: str, known: Callable[[Registry], frozenset[str]], also: tuple[str, ...] = ()) -> Checker:
    def check(value: Any, path: str, errors: list[ValidationError]) -> None:
        ids = known(registry())
        if not isinstance(value, str):
            errors.append(ValidationError(path, f"must be a string, got {_type(value)}"))
        elif value not in ids and value not in also:
            errors.append(ValidationError(path, f"not in the vetted registry; known {kind}: {', '.join(sorted(ids)) or 'none'}"))

    return check


_tool_id = _registry_id("tools", lambda r: r.tools)
_base_id = _registry_id("bases", lambda r: frozenset(r.bases))


def _mapping(fields: dict[str, tuple[bool, Checker]], extra: Callable[[dict, str, list[ValidationError]], None] | None = None) -> Checker:
    def check(value: Any, path: str, errors: list[ValidationError]) -> None:
        if not isinstance(value, dict):
            errors.append(ValidationError(path, f"must be a mapping, got {_type(value)}"))
            return
        for key in value:
            if key not in fields:
                errors.append(ValidationError(_join(path, str(key)), "unknown key"))
        for key, (required, checker) in fields.items():
            if key not in value:
                if required:
                    errors.append(ValidationError(_join(path, key), "required"))
            elif value[key] is None:
                errors.append(ValidationError(_join(path, key), "must not be null; omit the key instead"))
            else:
                checker(value[key], _join(path, key), errors)
        if extra:
            extra(value, path, errors)

    return check


def _list(item: Checker) -> Checker:
    def check(value: Any, path: str, errors: list[ValidationError]) -> None:
        if not isinstance(value, list):
            errors.append(ValidationError(path, f"must be a list, got {_type(value)}"))
            return
        for i, entry in enumerate(value):
            item(entry, f"{path}[{i}]", errors)

    return check


# --- components -------------------------------------------------------------


def _tool_source(value: dict, path: str, errors: list[ValidationError]) -> None:
    if ("id" in value) == ("mcp" in value):
        errors.append(ValidationError(_join(path, "id"), "exactly one of id (a tool) or mcp (an MCP server) is required"))


def _external_harness(value: dict, path: str, errors: list[ValidationError]) -> None:
    if value.get("provider") == "external" and "harness" not in value:
        errors.append(ValidationError(_join(path, "harness"), "required when provider is external"))


def _prompt_size(value: dict, path: str, errors: list[ValidationError]) -> None:
    cap = value.get("max_chars")
    system = value.get("system")
    guardrails = value.get("guardrails")
    if not isinstance(cap, int) or not isinstance(system, str) or not isinstance(guardrails, (list, type(None))):
        return
    size = len(system) + sum(len(g) for g in guardrails or [] if isinstance(g, str))
    if size > cap:
        errors.append(ValidationError(path, f"system and guardrails are {size} characters, over max_chars {cap}"))


COMPONENT_SCHEMAS: dict[str, Checker] = {
    "model": _mapping(
        {
            "adapter": (True, _registry_id("adapters", lambda r: r.adapters)),
            "route": (True, _string()),
            "effort": (False, _enum("low", "medium", "high", "max")),
            "budget": (False, _mapping({"max_tokens": (False, _int()), "max_usd": (False, _amount)})),
            "credential": (False, _secret_ref),
        }
    ),
    "tools": _list(
        _mapping(
            {
                "id": (False, _tool_id),
                "mcp": (False, _registry_id("MCP servers", lambda r: r.mcp_servers)),
                "guidance": (False, _string()),
            },
            extra=_tool_source,
        )
    ),
    "bootstrap": _mapping(
        {
            "tools": (True, _list(_tool_id)),
            "promote": (True, _enum("on_first_tool_call", "on_first_turn", "never")),
        }
    ),
    "prompt": _mapping(
        {
            "system": (True, _string()),
            "guardrails": (False, _list(_string())),
            "max_chars": (False, _int()),
        },
        extra=_prompt_size,
    ),
    "context_policy": _mapping(
        {
            "compaction": (True, _enum("none", "summarize", "truncate")),
            "compact_at": (False, _fraction),
            "spill": (False, _mapping({"threshold_chars": (True, _int())})),
            "prune": (False, _enum("none", "oldest_tool_results")),
        }
    ),
    "memory": _mapping(
        {
            "long_term": (True, _enum("none", "facts_file")),
            "session": (True, _enum("none", "local")),
            "retrieval": (False, _enum("none", "keyword", "semantic")),
        }
    ),
    "skills": _list(_registry_id("skills", lambda r: r.skills)),
    "planner": _mapping({"mode": (True, _enum("none", "todo", "plan_mode", "goal"))}),
    "subagents": _list(
        _mapping(
            {
                "name": (True, _name),
                "provider": (True, _enum("fresh", "fork", "external")),
                "harness": (False, _base_id),
                "description": (False, _string()),
                "prompt": (False, _string()),
                "tools": (False, _list(_tool_id)),
            },
            extra=_external_harness,
        )
    ),
    "sandbox": _mapping(
        {
            "tier": (True, _enum("read_only", "workspace_write", "full")),
            "fs": (False, _mapping({"read": (False, _list(_string())), "write": (False, _list(_string()))})),
            "network": (True, _enum("none", "allowlist", "open")),
            "hosts": (False, _list(_string())),
            "approval": (True, _enum("never", "on_request", "always")),
        }
    ),
    # Declarative policy only: when, which tool, what to do. Never a program to run.
    "hooks": _list(
        _mapping(
            {
                "on": (True, _enum("pre_tool", "post_tool", "pre_turn", "post_turn")),
                "tool": (False, _registry_id("tools", lambda r: r.tools, also=("*",))),
                "action": (True, _enum("allow", "deny", "ask", "log")),
                "reason": (False, _string()),
            }
        )
    ),
    "stop_rule": _mapping(
        {
            "max_steps": (False, _int()),
            "max_tokens": (False, _int()),
            "max_seconds": (False, _int()),
            "done": (False, _enum("final_answer", "no_tool_calls")),
            "repeat_call_limit": (False, _int()),
        }
    ),
    "evaluator": _mapping(
        {
            "tasks": (True, _string()),
            "judge": (True, _enum("exact", "contains", "model")),
            "judge_model": (False, _string()),
        }
    ),
}


def _manifest_schema(is_base: bool) -> Checker:
    fields: dict[str, tuple[bool, Checker]] = {
        "name": (True, _name),
        "description": (False, _string(nonempty=False)),
    }
    if not is_base:
        fields["base"] = (True, _base_id)
    for component in COMPONENTS:
        fields[component] = (is_base, COMPONENT_SCHEMAS[component])
    return _mapping(fields)


# --- code scan --------------------------------------------------------------


def _scan_code(value: Any, path: str, errors: list[ValidationError]) -> None:
    if isinstance(value, str):
        label = code_shape(value)
        if label:
            errors.append(ValidationError(path, f"looks like code ({label}); a manifest is data only"))
    elif isinstance(value, dict):
        for key, child in value.items():
            child_path = _join(path, str(key))
            if isinstance(key, str) and key.lower() in CODE_KEYS:
                hint = "; hooks are declarative policy only: {on, tool, action}" if path.startswith("hooks") else ""
                errors.append(ValidationError(child_path, f"code is not allowed ({key!r} key); a manifest is data only{hint}"))
            elif isinstance(key, str) and code_shape(key):
                errors.append(ValidationError(child_path, f"key looks like code ({code_shape(key)}); a manifest is data only"))
            _scan_code(child, child_path, errors)
    elif isinstance(value, list):
        for i, child in enumerate(value):
            _scan_code(child, f"{path}[{i}]", errors)


def validate(data: Any, *, is_base: bool = False) -> list[ValidationError]:
    """Validate a parsed manifest. Returns all errors found.

    ``is_base`` validates a base harness: all 13 components required, no ``base`` key.
    """
    code: list[ValidationError] = []
    _scan_code(data, "", code)
    errors: list[ValidationError] = []
    _manifest_schema(is_base)(data, "", errors)
    # A code key is refused as code; do not also report it as an unknown key.
    code_paths = {e.path for e in code}
    errors = code + [e for e in errors if not (e.path in code_paths and e.message == "unknown key")]
    seen: set[tuple[str, str]] = set()
    unique = []
    for err in errors:
        if (err.path, err.message) not in seen:
            seen.add((err.path, err.message))
            unique.append(err)
    return unique
