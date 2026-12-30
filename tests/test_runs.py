"""The run store and its reader, offline.

No harness runs here. A run is written through the store API, the way the launcher will, with
session logs in the event shapes the design names. The reader is `ritma runs`.
"""
import json
import os

import pytest

from ritma.cli import main
from ritma import runs

# Event shapes as upstream writes its durable session log at the pin (687f282): the header line, then
# `{"type": ..., "data": ...}` rows; a turn's end reason is an envelope {"kind": ...}. Read from
# snapshots/sdk/text-turn/session.v4.jsonl and packages/core/session/src/types.ts (TurnEndReasonMap).
HEAD = {"type": "session", "version": 4, "id": "s1"}


def end(kind):
    return {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": kind}}}


START = {"type": "turn/start", "data": {"turn": 1}}
DONE = [HEAD, START, {"type": "assistant/message", "data": {}}, end("completed")]
FAILED = [HEAD, START, end("error")]
CUT = [HEAD, START, {"type": "assistant/message", "data": {}}]
# Upstream may log events after the end of a turn (feedback); the turn still completed.
TRAILING = DONE + [{"type": "feedback/message-delete", "data": {}}]
# A second turn that started and never ended: the run did not finish its work.
REOPENED = DONE + [{"type": "turn/start", "data": {"turn": 2}}]
INTERRUPTED = [HEAD, START, end("interrupted")]
MANIFEST = {"name": "probe", "base": "deepseek-harness"}


def finished(home, events, exit_code=0, denials=()):
    run = runs.start(home, MANIFEST, argv=["dsh", "--profile", "headless", "--json", "-"], env_names=["PATH"])
    runs.finish(home, run, exit_code=exit_code, session=[json.dumps(e) for e in events], denials=list(denials))
    return run


def show(home, run_id, capsys):
    code = main(["runs", "--home", str(home), "show", run_id, "--json"])
    out = capsys.readouterr()
    return code, json.loads(out.out) if code == 0 else out.err


def test_success_needs_exit_zero_and_the_end_event(tmp_path, capsys):
    code, record = show(tmp_path, finished(tmp_path, DONE), capsys)
    assert code == 0 and record["status"] == "succeeded"
    assert record["end_reason"] == "completed" and record["session_format"] == 4


@pytest.mark.parametrize("events,exit_code,status", [
    (FAILED, 0, "failed"), (CUT, 0, "incomplete"), (DONE, 1, "failed"), (INTERRUPTED, 0, "failed"),
    (REOPENED, 0, "incomplete"), (TRAILING, 0, "succeeded")])
def test_status_follows_the_last_turn_and_the_exit_code(tmp_path, capsys, events, exit_code, status):
    code, record = show(tmp_path, finished(tmp_path, events, exit_code), capsys)
    assert code == 0 and record["status"] == status


def test_a_run_that_never_finished_reads_incomplete(tmp_path, capsys):
    run = runs.start(tmp_path, MANIFEST, argv=["dsh"], env_names=[])
    code, record = show(tmp_path, run, capsys)
    assert record["status"] == "incomplete"


def test_refusal_is_a_run_and_names_the_expected_value(tmp_path, capsys):
    run = runs.refuse(tmp_path, MANIFEST, field="source.commit", reason="pin mismatch", expected="687f282")
    code, record = show(tmp_path, run, capsys)
    assert record["status"] == "refused"
    assert record["refusal"] == {"field": "source.commit", "reason": "pin mismatch", "expected": "687f282"}
    assert main(["runs", "--home", str(tmp_path), "list"]) == 0
    assert f"{run} refused" in capsys.readouterr().out


def test_denials_are_shown(tmp_path, capsys):
    run = finished(tmp_path, DONE, denials=["deny file-write-data /etc/passwd"])
    _, record = show(tmp_path, run, capsys)
    assert record["denials"] == ["deny file-write-data /etc/passwd"]


def test_env_values_are_never_stored(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-should-not-appear")
    run = runs.start(tmp_path, MANIFEST, argv=["dsh"], env_names=["DEEPSEEK_API_KEY"])
    stored = "".join(p.read_text() for p in (tmp_path / "runs" / run).iterdir())
    assert "sk-should-not-appear" not in stored and "DEEPSEEK_API_KEY" in stored


def test_damaged_record_is_refused_naming_the_file(tmp_path, capsys):
    run = finished(tmp_path, DONE)
    (tmp_path / "runs" / run / "record.json").write_text("{not json")
    code, err = show(tmp_path, run, capsys)
    assert code == 1 and "record.json" in err


def test_session_changed_after_finish_is_refused(tmp_path, capsys):
    run = finished(tmp_path, DONE)
    with (tmp_path / "runs" / run / "session.jsonl").open("a") as fh:
        fh.write('{"type": "extra"}\n')
    code, err = show(tmp_path, run, capsys)
    assert code == 1 and "session.jsonl" in err


def test_unknown_or_path_like_run_id_is_refused(tmp_path, capsys):
    for run_id in ("missing", "../../etc", "a/b"):
        code, err = show(tmp_path, run_id, capsys)
        assert code == 1 and "run" in err


# --- the contract APU reads (`ritma runs show --json`, `ritma runs list --json`) ---------------

def json_cli(home, *args):
    import contextlib, io
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(["runs", "--home", str(home), *args, "--json"])
    return code, json.loads(out.getvalue())


def test_show_json_carries_the_contract_version_and_its_keys(tmp_path):
    code, record = json_cli(tmp_path, "show", finished(tmp_path, DONE))
    assert code == 0 and record["ritma_runs"] == 1
    assert {"run", "status", "manifest_sha256", "exit_code", "end_reason", "denials"} <= set(record)


def test_show_json_reports_a_read_error_as_data_naming_the_file(tmp_path):
    run = finished(tmp_path, DONE)
    (tmp_path / "runs" / run / "record.json").write_text("{not json")
    code, body = json_cli(tmp_path, "show", run)
    assert code == 1
    assert body["ritma_runs"] == 1 and body["error"]["file"] == "record.json" and body["run"] == run


def test_show_json_no_such_run_is_its_own_error(tmp_path):
    code, body = json_cli(tmp_path, "show", "20260101T000000Z-00000000")
    assert code == 1 and body["error"]["file"] is None and "no such run" in body["error"]["reason"]


def test_list_json_keeps_readable_runs_next_to_damaged_ones(tmp_path):
    good, bad = finished(tmp_path, DONE), finished(tmp_path, DONE)
    with (tmp_path / "runs" / bad / "session.jsonl").open("a") as fh:
        fh.write("{}\n")
    code, body = json_cli(tmp_path, "list")
    assert code == 1 and body["ritma_runs"] == 1
    rows = {row["run"]: row for row in body["runs"]}
    assert rows[good]["status"] == "succeeded"
    assert rows[bad]["error"]["file"] == "session.jsonl"


# --- B1: a deeply nested JSON file or line must not crash the store or its reader ----

NESTED = "[" * 200000 + "]" * 200000


def test_nested_record_is_a_read_error_and_hides_no_other_run(tmp_path):
    good, bad = finished(tmp_path, DONE), finished(tmp_path, DONE)
    (tmp_path / "runs" / bad / "record.json").write_text(NESTED)
    code, body = json_cli(tmp_path, "show", bad)
    assert code == 1 and body["error"]["file"] == "record.json"
    code, body = json_cli(tmp_path, "list")
    rows = {row["run"]: row for row in body["runs"]}
    assert code == 1 and rows[good]["status"] == "succeeded" and rows[bad]["error"]["file"] == "record.json"


def test_nested_session_line_does_not_crash_finish(tmp_path):
    run = runs.start(tmp_path, MANIFEST, argv=["dsh"], env_names=[])
    status = runs.finish(tmp_path, run, exit_code=0, session=[json.dumps(e) for e in DONE] + [NESTED], denials=[])
    assert status == "succeeded"  # an unparseable trailing line is not an event; the turn completed


def test_read_error_names_the_kind_not_a_path(tmp_path):
    run = finished(tmp_path, DONE)
    (tmp_path / "runs" / run / "record.json").unlink()
    code, body = json_cli(tmp_path, "show", run)
    assert code == 1 and str(tmp_path) not in body["error"]["reason"]


# --- a record that parses as an object but is not a record is a read error, as data ---------------------

@pytest.mark.parametrize("body", ["{}", '{"run": "x"}', '{"status": 3, "run": "x"}', '{"status": "succeeded"}'])
def test_record_without_a_status_or_run_is_a_read_error_and_hides_no_other_run(tmp_path, body):
    good, bad = finished(tmp_path, DONE), finished(tmp_path, DONE)
    code, listed = json_cli(tmp_path, "list")
    assert code == 0 and {row["status"] for row in listed["runs"]} == {"succeeded"}  # control: both read
    (tmp_path / "runs" / bad / "record.json").write_text(body)
    rows = {row["run"]: row for row in runs.list_runs(tmp_path)}
    assert rows[good] == {"run": good, "status": "succeeded"}
    assert rows[bad]["error"] == {"file": "record.json", "reason": "not a record"}
    code, listed = json_cli(tmp_path, "list")
    assert code == 1 and listed["ritma_runs"] == 1 and len(listed["runs"]) == 2
    code, shown = json_cli(tmp_path, "show", bad)
    assert code == 1 and shown["run"] == bad and shown["error"]["file"] == "record.json"
    assert main(["runs", "--home", str(tmp_path), "list"]) == 1  # the plain listing does not crash either
    assert main(["runs", "--home", str(tmp_path), "show", bad]) == 1


def test_a_new_home_and_its_runs_dir_are_private_under_umask_022(tmp_path):
    """review point 3: Path.mkdir(parents=True, mode=0o700) applies the mode to the leaf only, so ~/.ritma and runs/
    were 0755 and other local users could list run ids. Every level ritma creates is 0700."""
    home = tmp_path / "home" / ".ritma"
    old = os.umask(0o022)
    try:
        runs.refuse(home, {"operation": "probe"}, field="probe", reason="probe")
    finally:
        os.umask(old)
    assert oct(home.stat().st_mode & 0o777) == oct(0o700)
    assert oct((home / "runs").stat().st_mode & 0o777) == oct(0o700)
    assert [oct(d.stat().st_mode & 0o777) for d in (home / "runs").iterdir()] == [oct(0o700)]


def test_an_existing_home_keeps_its_mode_and_its_new_runs_dir_is_private(tmp_path):
    """ritma does not chmod a home the user already made (control); the runs/ level it creates is 0700."""
    home = tmp_path / ".ritma"
    home.mkdir(mode=0o750)
    home.chmod(0o750)
    runs.refuse(home, {"operation": "probe"}, field="probe", reason="probe")
    assert oct(home.stat().st_mode & 0o777) == oct(0o750)
    assert oct((home / "runs").stat().st_mode & 0o777) == oct(0o700)
