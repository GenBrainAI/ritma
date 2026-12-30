import json
import socket
import subprocess

import pytest

from ritma.cli import main
from ritma.fixtures import evaluate, record, replay


@pytest.fixture
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("external execution forbidden")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    return {"name": "fixture", "base": "claude-code"}


def test_replay_exact_unicode_and_newlines(offline):
    trace = record(offline, "שלום\n🙂\n")
    assert trace["input"]["messages"][1]["content"] == "שלום\n🙂\n"
    assert replay(json.loads(json.dumps(trace)))["output"] == "שלום\n🙂\n"
    assert trace["model_calls"] == 0


@pytest.mark.parametrize("field", ["input", "output", "config", "record_sha256", "runtime", "model_calls"])
def test_replay_refuses_changes(offline, field):
    trace = record(offline, "hello")
    trace[field] = "changed"
    with pytest.raises(ValueError):
        replay(trace)


def test_comparison_uses_same_tasks_and_detects_regression(offline):
    left = {**offline, "prompt": {"system": "correct"}}
    right = {**offline, "prompt": {"system": "incorrect"}}
    result = evaluate(left, right, [{"id": "one", "input": "question", "expected": "correct"}], "echo-system")
    assert [r["score"] for r in result["results"]] == [1, 0]
    assert result["score_delta_right_minus_left"] == -1
    assert result["model_calls"] == 0


@pytest.mark.parametrize("tasks", [[], [{"id": "a"}], [{"id": "a", "input": 3, "expected": "x"}],
    [{"id": "a", "input": "x", "expected": "x"}] * 2])
def test_bad_tasks(offline, tasks):
    with pytest.raises(ValueError):
        evaluate(offline, offline, tasks)


def test_cli_roundtrip_and_negative(offline, tmp_path, capsys):
    path = tmp_path / "manifest.yaml"
    path.write_text(json.dumps(offline))
    assert main(["fixture-record", str(path), "--input", "hello"]) == 0
    trace = json.loads(capsys.readouterr().out)
    output = tmp_path / "trace.json"
    output.write_text(json.dumps(trace))
    assert main(["fixture-replay", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["matched"] is True
    trace["output"] = "wrong"
    output.write_text(json.dumps(trace))
    assert main(["fixture-replay", str(output)]) == 1
    assert "mismatch" in capsys.readouterr().err
    tasks = tmp_path / "tasks.json"
    tasks.write_text('[{"id":"one","input":"hello","expected":"hello"}]')
    assert main(["fixture-evaluate", str(path), str(path), str(tasks), "--mode", "echo-user"]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["passed"] == 1
    output.write_text('{"mode":"echo-user","mode":"echo-system"}')
    assert main(["fixture-replay", str(output)]) == 1
    assert "duplicate" in capsys.readouterr().err


# --- replay names the step it refuses (deleted or changed model-visible entry) ---

def test_replay_names_deleted_user_step(offline):
    trace = record(offline, "hello")
    del trace["input"]["messages"][1]
    with pytest.raises(ValueError, match=r"input\.messages\[1\]"):
        replay(trace)


def test_replay_names_deleted_system_step(offline):
    trace = record(offline, "hello")
    del trace["input"]["messages"][0]
    with pytest.raises(ValueError, match=r"input\.messages\[0\]"):
        replay(trace)


def test_replay_names_changed_system_step(offline):
    trace = record(offline, "hello")
    trace["input"]["messages"][0]["content"] = "changed"
    with pytest.raises(ValueError, match=r"input\.messages\[0\]\.content"):
        replay(trace)


def test_replay_control_unchanged_trace_passes(offline):
    trace = record(offline, "hello")
    assert replay(trace)["matched"] is True


# --- the comparison must see the tools a patch changes ---

TOOLS_BASE = {"name": "fixture", "base": "claude-code", "tools": [{"id": "read_file"}, {"id": "grep"}]}
TOOLS_BROKEN = {"name": "fixture", "base": "claude-code", "tools": []}


def test_f6_control_identical_manifests_score_equal(offline):
    tasks = [{"id": "t1", "input": "question", "expected": "question"}]
    result = evaluate(TOOLS_BASE, TOOLS_BASE, tasks)
    assert result["score_delta_right_minus_left"] == 0


def test_f6_empty_tools_patch_scores_lower_on_tool_task(offline):
    base_trace = record(TOOLS_BASE, "question", "echo-visible")
    tasks = [{"id": "t1", "input": "question", "expected": base_trace["output"]}]
    result = evaluate(TOOLS_BASE, TOOLS_BROKEN, tasks)
    assert [r["score"] for r in result["results"]] == [1, 0]
    assert result["score_delta_right_minus_left"] == -1


def test_f6_default_mode_is_visible_to_tools(offline, tmp_path, capsys):
    path = tmp_path / "base.json"
    broken = tmp_path / "broken.json"
    path.write_text(json.dumps(TOOLS_BASE))
    broken.write_text(json.dumps(TOOLS_BROKEN))
    base_trace = record(TOOLS_BASE, "question", "echo-visible")
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps([{"id": "t1", "input": "question", "expected": base_trace["output"]}]))
    assert main(["fixture-evaluate", str(path), str(broken), str(tasks)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["score_delta_right_minus_left"] == -1
    assert result["mode"] == "echo-visible"


def test_f6_echo_user_refuses_tool_only_difference(offline):
    tasks = [{"id": "t1", "input": "question", "expected": "question"}]
    with pytest.raises(ValueError, match="echo-user"):
        evaluate(TOOLS_BASE, TOOLS_BROKEN, tasks, "echo-user")


# --- a config-only difference no mode can show must be refused, never scored ---

def test_config_only_difference_is_refused_in_every_mode(offline):
    import copy
    from pathlib import Path
    from ritma.fixtures import manifest
    base = manifest(str(Path(__file__).resolve().parents[1] / "examples" / "claude-code-reviewer.yaml"))
    changed = copy.deepcopy(base)
    changed["sandbox"]["approval"] = "never" if base["sandbox"].get("approval") != "never" else "always"
    tasks = [{"id": "t1", "input": "question", "expected": "question"}]
    for mode in ("echo-user", "echo-system", "echo-visible"):
        with pytest.raises(ValueError, match="config"):
            evaluate(base, changed, tasks, mode)


def test_tools_difference_still_refused_under_echo_user(offline):
    tasks = [{"id": "t1", "input": "question", "expected": "question"}]
    with pytest.raises(ValueError, match="echo-user"):
        evaluate(TOOLS_BASE, TOOLS_BROKEN, tasks, "echo-user")
