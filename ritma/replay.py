"""``ritma bench-replay``: rebuild the model-visible inputs of a bench run, step by step, from its log.

A run directory holds ``argv.json`` (the ``claude -p`` command) and ``stream.jsonl`` (its stream-json log).
A step is one model response: the assistant events that share a ``message.id`` within a thread (the main
loop, or one subagent, named by ``parent_tool_use_id``). The input of step k is the thread's opening
message and every earlier step's assistant content and tool results, in order. The main thread opens with
the ``-p`` prompt under ``--system-prompt`` and the init event's tools; a subagent's thread opens with the
``prompt`` of the ``Agent`` call that started it, under its ``--agents`` prompt when it is one of ours.

What stream-json does not show, and so no replay from it can rebuild: the system text Claude Code adds to
``--system-prompt`` (environment, tool definitions and descriptions, memory, skills), a built-in agent's
system prompt, and the user turn that wakes the main loop after a background task (a notification). Each
such gap is named in the step (``hidden``), never filled in. Runs of the other bench targets (codex, cursor) are
rebuilt by ``ritma.replay_targets``, in the same shape, with their own gaps named.

Checks, each naming the step: every tool call of a step has its result before the next step of its
thread, every result answers a call of that step, every subagent thread was started by a call. At bench
time ``replay.json`` records each step's input and output digests; replay compares them, so removing any
model-visible entry (a thinking or text block too) fails at the first step it changes.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

VERSION = 1
MAIN = "main"
HIDDEN_SYSTEM = "Claude Code's own system text (environment, tool definitions, memory, skills) is not in stream-json"
HIDDEN_AGENT = "a built-in agent's system prompt is not in stream-json"
HIDDEN_WAKE = "the user turn that woke the main loop (a background task notification) is not in stream-json"


class ReplayError(ValueError):
    """A log that does not rebuild; the message names the step."""


def _digest(value: Any) -> str:
    body = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _flag(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


def _events(log: Path) -> list[dict]:
    events = []
    for number, line in enumerate(log.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError as exc:
            raise ReplayError(f"stream.jsonl line {number}: not JSON") from exc
        if isinstance(event, dict):
            events.append(event)
    return events


def _blocks(event: dict) -> list[dict]:
    content = (event.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def rebuild(run: str | Path) -> dict:
    """The steps of a run, rebuilt from its log and argv. Raises ReplayError naming the step."""
    run = Path(run)
    argv = json.loads((run / "argv.json").read_text(encoding="utf-8"))
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise ReplayError("argv.json: not a list of strings")
    from ritma import replay_targets
    target = replay_targets.target_of(argv)
    if target != "claude-code":
        rebuilt = getattr(replay_targets, f"rebuild_{target}")(run, argv, ReplayError, _digest)
        return {"version": VERSION, "argv_sha256": _digest(argv), "claude_code": None, **rebuilt}
    # The prompt is the word after the last `--`, which is the last but one word (as bench writes it);
    # a command without it is older and puts the prompt right after -p.
    prompt = argv[-1] if len(argv) > 1 and argv[-2] == "--" else _flag(argv, "-p")
    system = _flag(argv, "--system-prompt")
    if prompt is None or system is None:
        raise ReplayError("argv.json: no -p prompt or --system-prompt")
    agents = json.loads(_flag(argv, "--agents") or "{}")
    events = _events(run / "stream.jsonl")
    init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), None)
    if init is None:
        raise ReplayError("init: no init event, so the tools the model saw are unknown")
    asked = set((_flag(argv, "--tools") or "").split(",")) - {""}
    offered = [t for t in init.get("tools", []) if not t.startswith("mcp__")]
    extra = [t for t in offered if t not in asked and not (t == "Task" and "Agent" in asked)]
    if extra:
        raise ReplayError(f"init: offers {', '.join(extra)}, which --tools did not ask for")

    calls: dict[str, dict] = {}  # tool_use id -> the call (any thread)
    threads: dict[str, dict] = {}
    order: list[tuple[str, int]] = []  # (thread, step index) in log order

    def thread(name: str, event: dict) -> dict:
        if name not in threads:
            if name == MAIN:
                head = {"system": system, "tools": offered, "opening": prompt, "hidden": [HIDDEN_SYSTEM]}
            else:
                call = calls.get(name)
                if call is None:
                    raise ReplayError(f"agent {name}: no Agent call in the log started this thread")
                kind = event.get("subagent_type") or (call.get("input") or {}).get("subagent_type")
                ours = agents.get(kind) if isinstance(kind, str) else None
                head = {"system": ours["prompt"] if ours else None, "tools": ours.get("tools") if ours else None,
                        "opening": (call.get("input") or {}).get("prompt"), "hidden": [] if ours else [HIDDEN_AGENT],
                        "agent": kind}
            threads[name] = {**head, "steps": []}
        return threads[name]

    for event in events:
        kind = event.get("type")
        if kind not in ("assistant", "user"):
            continue
        name = event.get("parent_tool_use_id") or MAIN
        current = thread(name, event)
        steps = current["steps"]
        if kind == "assistant":
            mid = (event.get("message") or {}).get("id")
            if not steps or steps[-1]["message_id"] != mid:
                steps.append({"message_id": mid, "assistant": [], "results": []})
                order.append((name, len(steps) - 1))
            for block in _blocks(event):
                steps[-1]["assistant"].append(block)
                if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                    calls[block["id"]] = block
        elif not steps:  # the thread's opening, when the log shows it: it must be what the call asked
            text = "".join(b.get("text", "") for b in _blocks(event) if b.get("type") == "text")
            if current["opening"] is not None and text != current["opening"]:
                raise ReplayError(f"{_label(name, 1)}: the logged opening differs from the prompt that started it")
            current["opening"] = text
        else:
            steps[-1]["results"].extend(_blocks(event))

    out = []
    for name, info in threads.items():
        messages: list[dict] = [{"role": "user", "content": info["opening"]}]
        for i, step in enumerate(info["steps"]):
            label = _label(name, i + 1)
            hidden = list(info["hidden"])
            if i:
                before = info["steps"][i - 1]
                called = [b["id"] for b in before["assistant"] if b.get("type") == "tool_use"]
                if not called and all(b.get("type") == "tool_result" for b in before["results"]):
                    # The previous step ended its turn and no user turn is logged: something unseen woke this one.
                    messages.append({"role": "user", "content": None, "hidden": HIDDEN_WAKE})
                    hidden.append(HIDDEN_WAKE)
                answered = [b.get("tool_use_id") for b in before["results"] if b.get("type") == "tool_result"]
                missing = [c for c in called if c not in answered]
                if missing:
                    raise ReplayError(f"{label}: its input lacks the result of {', '.join(missing)} "
                                      f"({', '.join(calls[c].get('name', '?') for c in missing)}), called at {_label(name, i)}")
            called_here = {b["id"] for b in step["assistant"] if b.get("type") == "tool_use"}
            stray = [b.get("tool_use_id") for b in step["results"]
                     if b.get("type") == "tool_result" and b.get("tool_use_id") not in called_here]
            if stray:
                raise ReplayError(f"{label}: a result answers {', '.join(map(str, stray))}, which {label} did not call")
            visible = {"system": info["system"], "tools": info["tools"], "messages": list(messages)}
            output = {"assistant": step["assistant"], "results": step["results"]}
            out.append({"step": label, "thread": name, "message_id": step["message_id"],
                        "messages": len(messages), "hidden": hidden,
                        "input_sha256": _digest(visible), "output_sha256": _digest(output), "input": visible})
            messages.append({"role": "assistant", "content": step["assistant"]})
            if step["results"]:
                messages.append({"role": "user", "content": step["results"]})
    rank = {(n, i): k for k, (n, i) in enumerate(order)}
    out.sort(key=lambda s: rank[(s["thread"], int(s["step"].rsplit(" ", 1)[1]) - 1)])
    return {"version": VERSION, "argv_sha256": _digest(argv), "claude_code": init.get("claude_code_version"),
            "steps": out}


def _label(name: str, n: int) -> str:
    return f"step {n}" if name == MAIN else f"agent {name} step {n}"


def record(run: str | Path, opening: str | None = None) -> dict:
    """The digests ``replay.json`` keeps for a finished run: no message bodies, only what replay compares.
    ``opening`` is the prompt the run was ordered: the main thread's first message must be it."""
    rebuilt = rebuild(run)
    if opening is not None:
        main = next((s for s in rebuilt["steps"] if s["thread"] == MAIN), None)
        if main is not None and main["input"]["messages"][0]["content"] != opening:
            raise ReplayError("step 1: the main thread does not open with the prompt the run was ordered")
    return {"version": VERSION, "argv_sha256": rebuilt["argv_sha256"],
            "steps": [{k: s[k] for k in ("step", "message_id", "input_sha256", "output_sha256")} for s in rebuilt["steps"]]}


def replay(run: str | Path) -> dict:
    """Rebuild a run and compare it with its ``replay.json``. Raises ReplayError naming the first step that differs."""
    run = Path(run)
    rebuilt = rebuild(run)
    recorded_path = run / "replay.json"
    if not recorded_path.is_file():
        return {**_summary(rebuilt), "recorded": False}
    recorded = json.loads(recorded_path.read_text(encoding="utf-8"))
    if recorded.get("argv_sha256") != rebuilt["argv_sha256"]:
        raise ReplayError("argv.json: differs from the argv the run recorded")
    got = {s["step"]: s for s in rebuilt["steps"]}
    for want in recorded.get("steps", []):
        have = got.get(want["step"])
        if have is None:
            raise ReplayError(f"{want['step']}: recorded, but the log no longer has it")
        for key, what in (("input_sha256", "input"), ("output_sha256", "output")):
            if have[key] != want[key]:
                raise ReplayError(f"{want['step']}: the rebuilt {what} differs from the recorded one")
    extra = [s["step"] for s in rebuilt["steps"] if s["step"] not in {w["step"] for w in recorded.get("steps", [])}]
    if extra:
        raise ReplayError(f"{extra[0]}: in the log but not recorded")
    return {**_summary(rebuilt), "recorded": True}


def _summary(rebuilt: dict) -> dict:
    return {"version": VERSION, "matched": True, "runtime": rebuilt.get("runtime", "claude-code"),
            "claude_code": rebuilt["claude_code"],
            "steps": [{k: s[k] for k in ("step", "message_id", "messages", "hidden", "input_sha256")}
                      for s in rebuilt["steps"]]}


def command(args) -> int:
    import sys
    try:
        if args.inputs:
            body = {s["step"]: s["input"] for s in rebuild(args.run)["steps"]}
            result = {**replay(args.run), "inputs": body}
        else:
            result = replay(args.run)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        print(f"bench-replay: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0
