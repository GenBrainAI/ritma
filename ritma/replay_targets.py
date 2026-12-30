"""``ritma bench-replay`` for runs that are not Claude Code: codex (``codex exec --json``) and cursor
(``cursor-agent -p --output-format stream-json``). ``ritma.replay`` dispatches here by the run's argv.

Each rebuilds the same shape as the Claude Code replay (steps with input and output digests and the
``hidden`` gaps each step names), from the run's ``argv.json`` and ``stream.jsonl`` only.

codex: the log has no model-call boundary, so a step is one completed item (an agent message, a shell
command, a file change, an MCP call, ...), and step k's input is the opening prompt under the
``developer_instructions`` of the argv plus every earlier item. Checks: every started item completes, with
the same type. Hidden: Codex's base instructions, tool definitions, environment context and host skills;
which items one model call produced; and, in code mode, the script the model passed to ``exec``.

cursor: a step is one model call, named by the ``model_call_id`` its tool calls carry; assistant text carries
no id and joins the next model call (or a final step). Step k's input is the prompt under the rule file the
runtime wrote (read back from the run's ``workspace/.cursor/rules/ritma.mdc``) plus every earlier step's
text, calls and results. Checks: every completed call was started, and every call of a step completes
before the next step. Hidden: Cursor's own system prompt, tool definitions and environment; thinking, which
the log streams without a model call id, so it is left out.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

HIDDEN_CODEX_SYSTEM = "Codex's base instructions, tool definitions, environment context and host skills are not in --json"
HIDDEN_CODEX_STEP = "codex exec --json marks no model-call boundary: a step is one item, not one model response"
HIDDEN_CODEX_CODE = "in code mode the script the model passed to exec is not logged, only the commands and patches it ran"
HIDDEN_CURSOR_SYSTEM = "Cursor's own system prompt, tool definitions and environment are not in stream-json"
HIDDEN_CURSOR_THINKING = "thinking is streamed without a model_call_id, so it is left out of every step"
RULE_END = "alwaysApply: true\n---\n"
CODEX_SKIPPED = ("error",)  # Codex's own warnings (e.g. a requirements notice), not model output


def target_of(argv: list) -> str:
    """Which CLI a bench argv ran: codex, cursor or claude-code."""
    if argv[1:3] == ["exec", "--json"]:
        return "codex"
    if "--output-format" in argv and "--trust" in argv and "--system-prompt" not in argv:
        return "cursor"
    return "claude-code"


def _after_dashes(argv: list, error) -> str:
    if len(argv) > 1 and argv[-2] == "--":
        return argv[-1]
    raise error("argv.json: no prompt after --")


def _events(log: Path, error) -> list[dict]:
    events = []
    for number, line in enumerate(log.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError as exc:
            raise error(f"stream.jsonl line {number}: not JSON") from exc
        if isinstance(event, dict):
            events.append(event)
    return events


def _steps(opening: str, system, raw: list[dict], hidden: list[str], digest) -> list[dict]:
    """Each raw step is {label, message_id, assistant, results}; the input is everything before it."""
    messages: list[dict] = [{"role": "user", "content": opening}]
    out = []
    for step in raw:
        visible = {"system": system, "tools": None, "messages": list(messages)}
        output = {"assistant": step["assistant"], "results": step["results"]}
        out.append({"step": step["label"], "thread": "main", "message_id": step["message_id"],
                    "messages": len(messages), "hidden": list(hidden),
                    "input_sha256": digest(visible), "output_sha256": digest(output), "input": visible})
        messages.append({"role": "assistant", "content": step["assistant"]})
        if step["results"]:
            messages.append({"role": "user", "content": step["results"]})
    return out


def rebuild_codex(run: Path, argv: list, error, digest) -> dict:
    prompt = _after_dashes(argv, error)
    system = None
    for i, arg in enumerate(argv[:-1]):
        if arg == "-c" and argv[i + 1].startswith("developer_instructions="):
            try:
                system = tomllib.loads("v = " + argv[i + 1].partition("=")[2])["v"]
            except tomllib.TOMLDecodeError as exc:
                raise error("argv.json: developer_instructions is not a TOML string") from exc
    if system is None:
        raise error("argv.json: no -c developer_instructions")
    started: dict[str, str] = {}
    raw = []
    for event in _events(run / "stream.jsonl", error):
        item = event.get("item")
        if not isinstance(item, dict) or item.get("type") in CODEX_SKIPPED:
            continue
        iid, kind = item.get("id"), item.get("type")
        if event.get("type") == "item.started":
            started[iid] = kind
        elif event.get("type") == "item.completed":
            label = f"step {len(raw) + 1}"
            if iid in started and started.pop(iid) != kind:
                raise error(f"{label} ({iid}): completed as {kind}, started as another type")
            body = {k: v for k, v in item.items() if k != "id"}
            # An item is the model's act and, for a tool, its outcome; the outcome is what the next step sees.
            raw.append({"label": label, "message_id": iid, "assistant": [body], "results": []})
    if started:
        iid = next(iter(started))
        raise error(f"step {len(raw) + 1} ({iid}): started as {started[iid]}, never completed")
    steps = _steps(prompt, system, raw, [HIDDEN_CODEX_SYSTEM, HIDDEN_CODEX_STEP, HIDDEN_CODEX_CODE], digest)
    return {"steps": steps, "runtime": "codex"}

def rebuild_cursor(run: Path, argv: list, error, digest) -> dict:
    prompt = _after_dashes(argv, error)
    rule_path = run / "workspace" / ".cursor" / "rules" / "ritma.mdc"
    if not rule_path.is_file():
        raise error("workspace/.cursor/rules/ritma.mdc: missing, so the system prompt the run had is unknown")
    rule = rule_path.read_text(encoding="utf-8")
    if RULE_END not in rule:
        raise error("workspace/.cursor/rules/ritma.mdc: not the rule file the runtime writes")
    system = rule.split(RULE_END, 1)[1].removesuffix("\n")
    events = _events(run / "stream.jsonl", error)
    if not any(e.get("type") == "system" and e.get("subtype") == "init" for e in events):
        raise error("init: no init event")
    raw: list[dict] = []
    pending: list[dict] = []  # assistant text not yet given to a model call
    calls: dict[str, dict] = {}  # call_id -> {step, done}

    def close(label_next: str) -> None:
        if raw:
            open_calls = [c for c, info in calls.items() if info["step"] == len(raw) - 1 and not info["done"]]
            if open_calls:
                raise error(f"{label_next}: {raw[-1]['label']} called {', '.join(open_calls)} and has no result for it")

    for event in events:
        kind = event.get("type")
        if kind == "assistant":
            content = (event.get("message") or {}).get("content")
            pending += [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        elif kind == "tool_call":
            cid, mid, call = event.get("call_id"), event.get("model_call_id"), event.get("tool_call") or {}
            name = next((k for k in call if k.endswith("ToolCall")), None)
            if event.get("subtype") == "started":
                if not raw or raw[-1]["message_id"] != mid:
                    label = f"step {len(raw) + 1}"
                    close(label)
                    raw.append({"label": label, "message_id": mid, "assistant": pending, "results": []})
                    pending = []
                args = (call.get(name) or {}).get("args") if name else None
                raw[-1]["assistant"].append({"type": "tool_call", "id": cid, "name": name, "args": args})
                calls[cid] = {"step": len(raw) - 1, "done": False}
            elif event.get("subtype") == "completed":
                if cid not in calls:
                    raise error(f"step {len(raw) or 1}: a result answers {cid}, which no step called")
                calls[cid]["done"] = True
                result = (call.get(name) or {}).get("result") if name else None
                raw[calls[cid]["step"]]["results"].append({"type": "tool_result", "id": cid, "result": result})
    if pending or not raw:
        label = f"step {len(raw) + 1}"
        close(label)
        raw.append({"label": label, "message_id": "final", "assistant": pending, "results": []})
    else:
        close("end of log")
    steps = _steps(prompt, system, raw, [HIDDEN_CURSOR_SYSTEM, HIDDEN_CURSOR_THINKING], digest)
    return {"steps": steps, "runtime": "cursor"}
