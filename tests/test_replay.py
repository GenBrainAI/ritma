"""Bench-replay rebuilds a run's model-visible inputs step by step from its stream-json log and argv.

known negative: a log with one model-visible entry removed fails replay, naming the step. Logs here come from the
fake claude (through bench) or are written by hand in Claude Code 2.1.318's event shapes; no model is called.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ritma import bench, replay
from test_bench import fake, manifest, tasks  # noqa: F401 (fixture)

ROOT = Path(__file__).resolve().parent.parent
SYSTEM = "You fix code."
AGENTS = {"explorer": {"description": "Reads.", "prompt": "You read.", "tools": ["Read"]}}


def write_run(path: Path, events: list[dict], agents: dict | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    argv = ["claude", "-p", "Fix it.", "--system-prompt", SYSTEM, "--tools", "Read,Edit,Agent"]
    if agents:
        argv += ["--agents", json.dumps(agents)]
    (path / "argv.json").write_text(json.dumps(argv))
    init = {"type": "system", "subtype": "init", "tools": ["Task", "Read", "Edit"], "claude_code_version": "2.1.318"}
    (path / "stream.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [init, *events]))
    return path


def a(mid, *blocks, thread=None, **extra):
    return {"type": "assistant", "parent_tool_use_id": thread, "message": {"id": mid, "content": list(blocks)}, **extra}


def u(*blocks, thread=None):
    return {"type": "user", "parent_tool_use_id": thread, "message": {"role": "user", "content": list(blocks)}}


def call(tid, name="Read", **inputs):
    return {"type": "tool_use", "id": tid, "name": name, "input": inputs}


def res(tid, text="ok"):
    return {"type": "tool_result", "tool_use_id": tid, "content": text}


THINK = {"type": "thinking", "thinking": "plan"}
CONVERSATION = [
    a("m1", THINK), a("m1", call("t1", file_path="a.py")), u(res("t1", "x = 1")),
    a("m2", call("t2", "Edit", file_path="a.py")), u(res("t2")),
    a("m3", {"type": "text", "text": "Done."}),
    {"type": "result", "subtype": "success", "num_turns": 3, "total_cost_usd": 0.01},
]


def recorded(tmp_path, events=CONVERSATION, agents=None):
    run = write_run(tmp_path / "run", events, agents)
    (run / "replay.json").write_text(json.dumps(replay.record(run)))
    return run


def drop(run: Path, line: int) -> None:
    lines = (run / "stream.jsonl").read_text().splitlines()
    (run / "stream.jsonl").write_text("\n".join(lines[:line] + lines[line + 1:]) + "\n")


def test_rebuilds_each_step_input_from_argv_init_and_earlier_steps(tmp_path):
    steps = replay.rebuild(write_run(tmp_path / "run", CONVERSATION))["steps"]
    assert [s["step"] for s in steps] == ["step 1", "step 2", "step 3"]
    first, third = steps[0]["input"], steps[2]["input"]
    assert first == {"system": SYSTEM, "tools": ["Task", "Read", "Edit"],
                     "messages": [{"role": "user", "content": "Fix it."}]}
    # Step 3 sees the prompt, step 1's thinking and call with its result, step 2's call with its result.
    assert [m["role"] for m in third["messages"]] == ["user", "assistant", "user", "assistant", "user"]
    assert third["messages"][1]["content"] == [THINK, call("t1", file_path="a.py")]
    assert third["messages"][2]["content"] == [res("t1", "x = 1")]
    # Claude Code's own system text is never in stream-json: each main step says so.
    assert all(replay.HIDDEN_SYSTEM in s["hidden"] for s in steps)


def test_replay_matches_the_recorded_digests(tmp_path):
    result = replay.replay(recorded(tmp_path))
    assert result["matched"] and result["recorded"] and len(result["steps"]) == 3


@pytest.mark.parametrize("line,step", [
    (1, "step 1: the rebuilt output differs"),            # a thinking block: only the digests see it
    (2, "step 1: a result answers t1, which step 1 did not call"),
    (3, "step 2: its input lacks the result of t1 (Read), called at step 1"),
    (4, "step 1: a result answers t2, which step 1 did not call"),  # step 2's call is gone
    (5, "step 3: its input lacks the result of t2 (Edit)"),
    (6, "step 3: recorded, but the log no longer has it"),
])
def test_one_entry_removed_fails_naming_the_step(tmp_path, line, step):
    # known negative: every model-visible entry of the log, removed in turn.
    run = recorded(tmp_path)
    drop(run, line)
    with pytest.raises(replay.ReplayError, match="^" + re.escape(step)):
        replay.replay(run)


def test_without_recorded_digests_the_structure_still_names_the_step(tmp_path):
    run = write_run(tmp_path / "run", CONVERSATION)
    drop(run, 3)
    with pytest.raises(replay.ReplayError, match="^step 2: its input lacks the result of t1"):
        replay.replay(run)


def test_changed_argv_fails(tmp_path):
    run = recorded(tmp_path)
    argv = json.loads((run / "argv.json").read_text())
    argv[argv.index("--system-prompt") + 1] = "Something else."
    (run / "argv.json").write_text(json.dumps(argv))
    with pytest.raises(replay.ReplayError, match="^argv.json: differs"):
        replay.replay(run)


def test_init_offering_a_tool_not_asked_for_fails(tmp_path):
    run = write_run(tmp_path / "run", CONVERSATION)
    lines = (run / "stream.jsonl").read_text().splitlines()
    lines[0] = json.dumps({"type": "system", "subtype": "init", "tools": ["Read", "Bash"]})
    (run / "stream.jsonl").write_text("\n".join(lines) + "\n")
    with pytest.raises(replay.ReplayError, match="^init: offers Bash"):
        replay.rebuild(run)


def test_subagent_thread_opens_with_its_call_prompt_under_our_agent_prompt(tmp_path):
    events = [a("m1", call("t1", "Agent", prompt="Find the bug.", subagent_type="explorer")),
              u({"type": "text", "text": "Find the bug."}, thread="t1"),
              a("s1", call("r1", file_path="a.py"), thread="t1", subagent_type="explorer"), u(res("r1"), thread="t1"),
              a("s2", {"type": "text", "text": "Line 3."}, thread="t1", subagent_type="explorer"),
              u(res("t1", "Line 3.")), a("m2", {"type": "text", "text": "Fixed."})]
    steps = {s["step"]: s for s in replay.replay(recorded(tmp_path, events, AGENTS))["steps"]}
    agent = replay.rebuild(tmp_path / "run")["steps"]
    second = next(s for s in agent if s["step"] == "agent t1 step 2")["input"]
    assert second["system"] == "You read." and second["tools"] == ["Read"]
    assert second["messages"][0] == {"role": "user", "content": "Find the bug."}
    assert list(steps) == ["step 1", "agent t1 step 1", "agent t1 step 2", "step 2"]
    assert steps["agent t1 step 1"]["hidden"] == []


def test_built_in_agent_and_wake_up_turns_are_named_hidden_not_filled_in(tmp_path):
    events = [a("m1", call("t1", "Agent", prompt="Look.", subagent_type="general-purpose")), u(res("t1", "started")),
              a("m2", {"type": "text", "text": "Waiting."}),
              a("g1", {"type": "text", "text": "Found."}, thread="t1", subagent_type="general-purpose"),
              a("m3", {"type": "text", "text": "Done."})]  # woken by a notification stream-json does not show
    steps = {s["step"]: s for s in replay.rebuild(write_run(tmp_path / "run", events))["steps"]}
    assert replay.HIDDEN_AGENT in steps["agent t1 step 1"]["hidden"]
    assert steps["agent t1 step 1"]["input"]["system"] is None
    assert replay.HIDDEN_WAKE in steps["step 3"]["hidden"]
    assert steps["step 3"]["input"]["messages"][-1] == {"role": "user", "content": None, "hidden": replay.HIDDEN_WAKE}


def test_thread_with_no_starting_call_fails(tmp_path):
    events = [a("m1", {"type": "text", "text": "hi"}), a("s1", {"type": "text", "text": "x"}, thread="tX")]
    with pytest.raises(replay.ReplayError, match="^agent tX: no Agent call"):
        replay.rebuild(write_run(tmp_path / "run", events))


def test_bench_records_replay_digests_and_the_cli_replays_them(tmp_path, fake):  # noqa: F811
    claude, _ = fake
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    run = Path(result["results"][0]["tasks"][0]["log"]).parent
    assert [s["step"] for s in json.loads((run / "replay.json").read_text())["steps"]] == ["step 1", "step 2"]
    ok = subprocess.run([sys.executable, "-m", "ritma", "bench-replay", str(run), "--inputs"],
                        capture_output=True, text=True, cwd=ROOT)
    assert ok.returncode == 0, ok.stderr
    body = json.loads(ok.stdout)
    assert body["matched"] and body["inputs"]["step 2"]["messages"][0]["content"].startswith("Make f return 2.")
    lines = (run / "stream.jsonl").read_text().splitlines()
    drop(run, next(i for i, l in enumerate(lines) if json.loads(l)["type"] == "user"))
    bad = subprocess.run([sys.executable, "-m", "ritma", "bench-replay", str(run)], capture_output=True, text=True, cwd=ROOT)
    assert bad.returncode == 1 and bad.stderr.startswith("bench-replay: step 2: its input lacks the result of t1")
