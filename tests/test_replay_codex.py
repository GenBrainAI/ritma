"""For codex runs, bench-replay rebuilds a codex exec --json log item by item and names what it cannot see.

known negative: a log with one item removed fails replay, naming the step. Runs come from the fake codex (through bench)
or are written by hand in codex exec --json 0.160's event shapes; no model is called.
"""
import json
from pathlib import Path

import pytest

from ritma import bench, replay
from ritma.replay_targets import HIDDEN_CODEX_CODE, HIDDEN_CODEX_STEP, HIDDEN_CODEX_SYSTEM, target_of
from ritma.runtimes import codex_argv
from test_bench_codex import config_of, fake, manifest, tasks  # noqa: F401 (fixture)

ARGV = codex_argv(config_of(manifest()[1]), "Fix it.", "codex")


def item(kind, iid, **body):
    return {"id": iid, "type": kind, **body}


EVENTS = [
    {"type": "thread.started", "thread_id": "t"},
    {"type": "item.completed", "item": item("error", "item_0", message="requirements notice")},
    {"type": "turn.started"},
    {"type": "item.completed", "item": item("agent_message", "item_1", text="Looking.")},
    {"type": "item.started", "item": item("command_execution", "item_2", command="ls", status="in_progress")},
    {"type": "item.completed", "item": item("command_execution", "item_2", command="ls", aggregated_output="a.py",
                                            exit_code=0, status="completed")},
    {"type": "item.started", "item": item("file_change", "item_3", status="in_progress")},
    {"type": "item.completed", "item": item("file_change", "item_3", changes=[{"path": "a.py"}], status="completed")},
    {"type": "item.completed", "item": item("agent_message", "item_4", text="Done.")},
    {"type": "turn.completed", "usage": {"input_tokens": 9}},
]


def write_run(path: Path, events=EVENTS, argv=ARGV) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "argv.json").write_text(json.dumps(argv))
    (path / "stream.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return path


def test_target_is_read_from_the_argv():
    assert target_of(ARGV) == "codex" and target_of(["claude", "-p", "x", "--system-prompt", "s"]) == "claude-code"


def test_a_step_per_item_under_the_developer_instructions(tmp_path):
    rebuilt = replay.rebuild(write_run(tmp_path / "run"))
    steps = rebuilt["steps"]
    assert rebuilt["runtime"] == "codex" and [s["message_id"] for s in steps] == ["item_1", "item_2", "item_3", "item_4"]
    first, last = steps[0]["input"], steps[-1]["input"]
    assert first["system"] == config_of(manifest()[1])["system_prompt"] and first["messages"] == [{"role": "user", "content": "Fix it."}]
    assert last["messages"][2]["content"][0]["aggregated_output"] == "a.py" and steps[-1]["messages"] == 4
    assert steps[0]["hidden"] == [HIDDEN_CODEX_SYSTEM, HIDDEN_CODEX_STEP, HIDDEN_CODEX_CODE]
    # Codex's own warnings are not model output.
    assert not any(m["content"][0].get("type") == "error" for s in steps for m in s["input"]["messages"][1:])


def test_bench_records_codex_digests_and_replay_matches(tmp_path, fake):
    codex, _ = fake
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(codex), logs=str(tmp_path / "logs"), target="codex")
    row = result["results"][0]["tasks"][0]
    assert "replay_error" not in row
    run = Path(row["log"]).parent
    assert (run / "replay.json").is_file()
    out = replay.replay(run)
    assert out["recorded"] is True and out["matched"] is True and out["runtime"] == "codex"


def test_removing_an_item_fails_naming_the_step(tmp_path):
    run = write_run(tmp_path / "run")
    (run / "replay.json").write_text(json.dumps(replay.record(run)))
    write_run(run, [e for e in EVENTS if (e.get("item") or {}).get("id") != "item_1"])
    with pytest.raises(replay.ReplayError, match="^step 1: the rebuilt output differs"):
        replay.replay(run)


def test_changing_a_tool_result_fails_at_the_next_step(tmp_path):
    run = write_run(tmp_path / "run")
    (run / "replay.json").write_text(json.dumps(replay.record(run)))
    edited = json.loads(json.dumps(EVENTS))
    edited[5]["item"]["aggregated_output"] = "b.py"
    write_run(run, edited)
    with pytest.raises(replay.ReplayError, match="^step 2: the rebuilt output differs"):
        replay.replay(run)


def test_a_started_item_that_never_completes_is_named(tmp_path):
    run = write_run(tmp_path / "run", EVENTS[:6] + [EVENTS[6]])
    with pytest.raises(replay.ReplayError, match=r"^step 3 \(item_3\): started as file_change, never completed"):
        replay.rebuild(run)


def test_an_item_completing_as_another_type_is_named(tmp_path):
    events = json.loads(json.dumps(EVENTS))
    events[5]["item"]["type"] = "file_change"
    with pytest.raises(replay.ReplayError, match=r"^step 2 \(item_2\): completed as file_change"):
        replay.rebuild(write_run(tmp_path / "run", events))


def test_an_argv_without_developer_instructions_is_refused(tmp_path):
    argv = [a for i, a in enumerate(ARGV) if not a.startswith("developer_instructions=") and
            not (a == "-c" and ARGV[i + 1].startswith("developer_instructions="))]
    with pytest.raises(replay.ReplayError, match="no -c developer_instructions"):
        replay.rebuild(write_run(tmp_path / "run", argv=argv))
