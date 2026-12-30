"""Offline instruments. No provider, subprocess, tool, or network execution."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ritma.build import build
from ritma.loader import load, read_limited

MODES = ("echo-user", "echo-system", "echo-visible")


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def read_json(path: str):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(read_limited(path), object_pairs_hook=unique,
                      parse_constant=lambda x: (_ for _ in ()).throw(ValueError(f"invalid constant: {x}")))


def manifest(path: str):
    data, errors = load(read_limited(path))
    if errors:
        raise ValueError("; ".join(map(str, errors)))
    return data


def visible_view(config: dict) -> tuple[str, list[str], dict]:
    """(system prompt, tools, MCP servers) the build target would show the model; data only, nothing runs."""
    if config.get("target") == "deepseek-harness":
        entries = {e["id"]: e for e in config["profile_patch"]}
        tools = [f"fs.{flag}" for flag, on in (entries["tool-fs"].get("config") or {}).items() if on]
        tools += [e["id"] for e in config["profile_patch"]
                  if e["id"].startswith("tool-") and e["id"] != "tool-fs" and not e.get("disabled")]
        return entries["system-prompt"]["config"]["personaPrefix"], tools, {}
    return config["system_prompt"], config["tools"], config["mcp_servers"]


def record(data, question: str, mode: str = "echo-user", target: str = "claude-code") -> dict:
    if mode not in MODES or not isinstance(question, str):
        raise ValueError("fixture requires a string question and a supported mode")
    config, errors = build(data, target)
    if errors:
        raise ValueError("; ".join(map(str, errors)))
    # This entire object is the fixture runtime's input boundary. The real Claude
    # CLI may add hidden input; this is deliberately NOT a Claude trace.
    system, tools, mcp = visible_view(config)
    visible = {"messages": [{"role": "system", "content": system},
                            {"role": "user", "content": question}],
               "tools": tools, "mcp_servers": mcp}
    # echo-visible shows what a patch can change: the system prompt and the tools the model sees.
    output = {"echo-user": question, "echo-system": system, "echo-visible": system + "\n" + ",".join(tools)}[mode]
    # `target` only when it is not claude-code, so every earlier trace replays byte-for-byte.
    body = {"version": 1, "runtime": "ritma-fixture", "model_calls": 0, **({"target": target} if target != "claude-code" else {}),
            "mode": mode, "manifest": data, "config": config,
            "input": visible, "input_sha256": digest(visible), "output": output}
    return {**body, "record_sha256": digest(body)}


STEP_ROLES = ("system", "user")


def first_difference(left, right, path: str = "") -> str | None:
    """Dotted path of the first value that differs, or None. Names the step that changed."""
    def child(key) -> str:
        return f"{path}.{key}" if path else str(key)
    if type(left) is not type(right):
        return path or "trace"
    if isinstance(left, dict):
        for key in sorted(set(left) | set(right), key=str):
            if key not in left or key not in right:
                return child(key)
            found = first_difference(left[key], right[key], child(key))
            if found:
                return found
        return None
    if isinstance(left, list):
        for index in range(max(len(left), len(right))):
            if index >= len(left) or index >= len(right):
                return f"{path}[{index}]"
            found = first_difference(left[index], right[index], f"{path}[{index}]")
            if found:
                return found
        return None
    return None if left == right else (path or "trace")


def replay(trace) -> dict:
    if not isinstance(trace, dict):
        raise ValueError("trace must be an object")
    messages = trace.get("input", {}).get("messages") if isinstance(trace.get("input"), dict) else None
    if not isinstance(messages, list):
        raise ValueError("fixture replay mismatch at input.messages: model-visible steps are missing")
    # Each model-visible step must be present and have its role, so a deleted step is named, not a crash.
    for index, role in enumerate(STEP_ROLES):
        if index >= len(messages) or not isinstance(messages[index], dict):
            raise ValueError(f"fixture replay mismatch at input.messages[{index}]: step is missing")
        if messages[index].get("role") != role:
            raise ValueError(f"fixture replay mismatch at input.messages[{index}].role: expected {role}")
    try:
        rebuilt = record(trace["manifest"], messages[1]["content"], trace["mode"],
                         trace.get("target", "claude-code"))
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("malformed fixture trace") from exc
    if canonical(trace) != canonical(rebuilt):
        where = first_difference(trace, rebuilt) or "trace"
        raise ValueError(f"fixture replay mismatch at {where}: record, compiled config, input, or output changed")
    return {"runtime": "ritma-fixture", "model_calls": 0, "matched": True,
            "input_sha256": rebuilt["input_sha256"], "output": rebuilt["output"]}


def check_tasks(tasks) -> None:
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("tasks must be a nonempty list")
    ids = set()
    for task in tasks:
        if (not isinstance(task, dict) or set(task) != {"id", "input", "expected"}
                or any(not isinstance(v, str) for v in task.values()) or not task["id"]):
            raise ValueError("each task requires string id, input, expected only")
        if task["id"] in ids:
            raise ValueError("duplicate task id")
        ids.add(task["id"])


# Which compared fields each mode's output can show. A difference outside this set is invisible to the
# scorer, so it would score both sides equal: the blind scorer. Refused, never silently scored.
MODE_COVERS = {"echo-user": frozenset(), "echo-system": frozenset({"system"}),
               "echo-visible": frozenset({"system", "tools"})}


def unshown_config(config: dict) -> dict:
    """The compiled config with the parts the visible view already carries removed."""
    return {k: v for k, v in config.items() if k not in ("system_prompt", "tools", "mcp_servers")}


def compared_fields(left, right) -> set[str]:
    a = record(left, "", "echo-visible")
    b = record(right, "", "echo-visible")
    fields = set()
    if a["input"]["messages"][0]["content"] != b["input"]["messages"][0]["content"]:
        fields.add("system")
    if a["input"]["tools"] != b["input"]["tools"]:
        fields.add("tools")
    if a["input"]["mcp_servers"] != b["input"]["mcp_servers"]:
        fields.add("mcp_servers")
    # A config difference is blind unless the tools change alone explains it. Probe: the left manifest
    # carrying the right tools. Any config left over after that (sandbox.approval -> allowed_tools, limits,
    # not_compiled, ...) reaches no model-visible surface, so no mode can show it: refused as "config".
    probe_source = dict(left)
    if "tools" in right:
        probe_source["tools"] = right["tools"]
    else:
        probe_source.pop("tools", None)
    probe = record(probe_source, "", "echo-visible")
    if canonical(unshown_config(probe["config"])) != canonical(unshown_config(b["config"])):
        fields.add("config")
    return fields


def evaluate(left, right, tasks, mode: str = "echo-visible") -> dict:
    if mode not in MODES:
        raise ValueError("unsupported fixture mode")
    check_tasks(tasks)
    blind = sorted(compared_fields(left, right) - MODE_COVERS[mode])
    if blind:
        # Name the modes that CAN show each field. No mode shows mcp_servers or config, so no hint for them.
        hint = {"system": "echo-visible or echo-system", "tools": "echo-visible"}
        advice = "; ".join(f"{f}: use {hint[f]}" for f in blind if f in hint) or "no mode can show it"
        raise ValueError(f"mode {mode} cannot show a difference in {', '.join(blind)}: the scorer would "
                         f"score both manifests equal ({advice}).")
    results = []
    for data in (left, right):
        rows = []
        for task in tasks:
            trace = record(data, task["input"], mode)
            rows.append({"id": task["id"], "passed": trace["output"] == task["expected"],
                         "expected": task["expected"], "trace": trace})
        passed = sum(row["passed"] for row in rows)
        results.append({"manifest_sha256": digest(data), "passed": passed,
                        "total": len(rows), "score": passed / len(rows), "tasks": rows})
    return {"version": 1, "runtime": "ritma-fixture", "model_calls": 0,
            "scorer": "fixture-exact", "mode": mode, "tasks_sha256": digest(tasks),
            "results": results, "score_delta_right_minus_left": results[1]["score"] - results[0]["score"]}
