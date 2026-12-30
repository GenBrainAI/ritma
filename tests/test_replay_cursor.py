"""For cursor runs, bench-replay rebuilds a cursor-agent stream-json log per model call.

known negative: a log with one tool call or text block removed fails replay, naming the step. Runs come from the fake
cursor-agent (through bench) or are written by hand in cursor-agent 2026.09.26's event shapes; no model is called.
"""
import json
from pathlib import Path

import pytest

from ritma import bench, replay
from ritma.replay_targets import HIDDEN_CURSOR_SYSTEM, HIDDEN_CURSOR_THINKING, target_of
from ritma.runtimes import RULE, cursor_argv
from test_bench_cursor import config_of, fake, manifest, tasks  # noqa: F401 (fixture)

CONFIG = config_of(manifest()[1])
ARGV = cursor_argv(CONFIG, "Fix it.", "cursor-agent")


def tc(sub, cid, mid, kind="readToolCall", **body):
    return {"type": "tool_call", "subtype": sub, "call_id": cid, "model_call_id": mid, "tool_call": {kind: body}}


def text(t):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}}


EVENTS = [
    {"type": "system", "subtype": "init", "model": "Gemini"},
    {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "Fix it."}]}},
    tc("started", "c1", "m0", args={"path": "a.py"}), tc("started", "c2", "m0", args={"path": "b.py"}),
    tc("completed", "c1", "m0", args={"path": "a.py"}, result={"success": {"content": "x = 1"}}),
    tc("completed", "c2", "m0", args={"path": "b.py"}, result={"success": {"content": "y = 2"}}),
    {"type": "thinking", "subtype": "delta", "text": "plan"},
    text("Editing."),
    tc("started", "c3", "m1", "editToolCall", args={"path": "a.py"}),
    tc("completed", "c3", "m1", "editToolCall", args={"path": "a.py"}, result={"success": {}}),
    text("Done."),
    {"type": "result", "subtype": "success", "is_error": False, "usage": {"inputTokens": 9}},
]


def write_run(path: Path, events=EVENTS, rule=True) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "argv.json").write_text(json.dumps(ARGV))
    (path / "stream.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    if rule:
        (path / "workspace" / ".cursor" / "rules").mkdir(parents=True, exist_ok=True)
        (path / "workspace" / ".cursor" / "rules" / "ritma.mdc").write_text(RULE + CONFIG["system_prompt"] + "\n")
    return path


def test_target_is_read_from_the_argv():
    assert target_of(ARGV) == "cursor"


def test_a_step_per_model_call_under_the_rule_text(tmp_path):
    rebuilt = replay.rebuild(write_run(tmp_path / "run"))
    steps = rebuilt["steps"]
    assert rebuilt["runtime"] == "cursor" and [s["message_id"] for s in steps] == ["m0", "m1", "final"]
    assert steps[0]["input"]["system"] == CONFIG["system_prompt"]
    assert steps[0]["input"]["messages"] == [{"role": "user", "content": "Fix it."}]
    # Text with no model call id joins the next model call; the last text is a final step.
    assert steps[1]["input"]["messages"][-1]["content"][1]["result"] == {"success": {"content": "y = 2"}}
    assert steps[2]["input"]["messages"][3]["content"][0] == {"type": "text", "text": "Editing."}
    assert steps[2]["input"]["messages"][1]["content"][0]["type"] == "tool_call"
    assert steps[2]["messages"] == 5 and steps[0]["hidden"] == [HIDDEN_CURSOR_SYSTEM, HIDDEN_CURSOR_THINKING]


def test_bench_records_cursor_digests_and_replay_matches(tmp_path, fake):
    cursor, _ = fake
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(cursor), logs=str(tmp_path / "logs"), target="cursor")
    row = result["results"][0]["tasks"][0]
    assert "replay_error" not in row
    out = replay.replay(Path(row["log"]).parent)
    assert out["recorded"] is True and out["runtime"] == "cursor"


def test_removing_a_text_block_fails_naming_the_step(tmp_path):
    run = write_run(tmp_path / "run")
    (run / "replay.json").write_text(json.dumps(replay.record(run)))
    write_run(run, [e for e in EVENTS if e != text("Editing.")])
    with pytest.raises(replay.ReplayError, match="^step 2: the rebuilt output differs"):
        replay.replay(run)


def test_changing_a_result_fails_at_the_step_that_made_the_call(tmp_path):
    run = write_run(tmp_path / "run")
    (run / "replay.json").write_text(json.dumps(replay.record(run)))
    edited = json.loads(json.dumps(EVENTS))
    edited[4]["tool_call"]["readToolCall"]["result"] = {"success": {"content": "x = 9"}}
    write_run(run, edited)
    with pytest.raises(replay.ReplayError, match="^step 1: the rebuilt output differs"):
        replay.replay(run)


def test_a_call_without_a_result_before_the_next_step_is_named(tmp_path):
    events = [e for e in EVENTS if not (e.get("subtype") == "completed" and e.get("call_id") == "c2")]
    with pytest.raises(replay.ReplayError, match="^step 2: step 1 called c2 and has no result for it"):
        replay.rebuild(write_run(tmp_path / "run", events))


def test_a_result_for_a_call_nobody_made_is_named(tmp_path):
    events = [e for e in EVENTS if not (e.get("subtype") == "started" and e.get("call_id") == "c3")]
    with pytest.raises(replay.ReplayError, match="a result answers c3, which no step called"):
        replay.rebuild(write_run(tmp_path / "run", events))


def test_a_run_without_the_rule_file_is_refused(tmp_path):
    with pytest.raises(replay.ReplayError, match="ritma.mdc: missing"):
        replay.rebuild(write_run(tmp_path / "run", rule=False))
