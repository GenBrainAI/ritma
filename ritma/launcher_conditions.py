"""launcher restriction classification; NEVER evidence of enforcement.

Input is the not_compiled report from a schema-validated DeepSeek build. A caller
must separately prove install/runtime isolation, limits, recording and cleanup.
No launcher calls this yet. Empty errors cannot authorize execution.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from ritma.errors import ValidationError

_FIXED = {
    "bootstrap.promote": "never", "bootstrap.tools": [],
    "context_policy.compaction": "none", "context_policy.prune": "none",
    "memory.long_term": "none", "memory.retrieval": "none",
    "memory.session": "local", "planner.mode": "none",
    "sandbox.network": "open", "stop_rule.done": "final_answer",
}
_ADVISORY = {"evaluator.tasks", "evaluator.judge", "evaluator.judge_model", "model.effort"}
_GUIDANCE = re.compile(r"tools\[(0|[1-9][0-9]*)\]\.guidance")
_HOOK = re.compile(r"hooks\[(0|[1-9][0-9]*)\]")


@dataclass(frozen=True)
class Classification:
    """Classification only: errors and network posture must be read separately."""

    errors: list[ValidationError]
    network: Literal["unenforced/open", "unclassified"]


def check_not_compiled(fields: dict[str, Any]) -> Classification:
    """Classify the closed design table, refusing unsupported values by field.

    This is not a replacement for manifest validation. In particular, omissions
    are not inferred to be safe defaults; the future launcher must accept only
    complete configurations produced by its own validated build. The result is
    deliberately not an error list: callers must inspect both errors and network.
    "unenforced/open" grants no network isolation; "unclassified" makes no claim.
    """
    errors: list[ValidationError] = []
    network = "unclassified"

    def refuse(path: str) -> None:
        errors.append(ValidationError(path, "unsupported launcher restriction; refused"))

    if not isinstance(fields, dict):
        return Classification([ValidationError("not_compiled", "must be a mapping")], network)
    for path, value in fields.items():
        if not isinstance(path, str):
            refuse("not_compiled")
        elif path in _FIXED:
            if type(value) is not type(_FIXED[path]) or value != _FIXED[path]:
                refuse(path)
            elif path == "sandbox.network":
                network = "unenforced/open"
        elif path == "sandbox.tier":
            if value not in ("read_only", "workspace_write"):
                refuse(path)
        elif path == "sandbox.fs":
            if not isinstance(value, dict):
                refuse(path)
                continue
            for key, scope in value.items():
                if key == "read" and scope == ["."]:
                    continue
                if key == "write" and (scope == [] or (
                    scope == ["."] and fields.get("sandbox.tier") == "workspace_write"
                )):
                    continue
                refuse(f"{path}.{key}" if isinstance(key, str) else path)
        elif path == "model.budget":
            # Maintainer decision pending: even a valid positive budget refuses.
            if not isinstance(value, dict) or not value:
                refuse(path)
            else:
                for key in value:
                    refuse(f"{path}.{key}" if isinstance(key, str) else path)
        elif path == "stop_rule.max_steps":
            if type(value) is not int or not 1 <= value <= 50:
                refuse(path)
        elif path in _ADVISORY or _GUIDANCE.fullmatch(path):
            if not isinstance(value, str) or not value.strip():
                refuse(path)
        elif _HOOK.fullmatch(path):
            if (not isinstance(value, dict) or value.get("action") != "log"
                    or value.get("on") not in ("pre_tool", "post_tool", "pre_turn", "post_turn")
                    or set(value) - {"action", "on", "tool", "reason"}
                    or any(not isinstance(v, str) for v in value.values())):
                refuse(path)
        else:
            refuse(path)
    return Classification(errors, network)
