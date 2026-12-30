"""Review points: B1 partial probe totals, B2 trusted wrapper launch status, B3 library rows.

Synthetic launchers only, no model call (SPEND=0). Each check carries a control that must keep passing.
"""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from ritma import bench, cli, fixtures, fs_sandbox
from test_bench import FAKE, fake, manifest as plain_manifest, tasks  # noqa: F401  (fake is a fixture)
from test_d7_fs_sandbox import manifest
from test_d7_layer2 import seatbelt_standin

ROOT = Path(__file__).resolve().parents[1]
INPUT = plain_manifest(name="weak", tools="[{id: read_file}]")[1]


# --- B1: an input probe whose second launch fails keeps the first run's call and charge -------------------------

def _improve_bench(tmp_path, claude, library):
    (tmp_path / "weak.yaml").write_text(INPUT)
    props = tmp_path / "proposals"
    props.mkdir(exist_ok=True)
    (props / "add-edit.yaml").write_text("tools: [{id: read_file}, {id: edit_file}]\n")
    return cli.main(["improve", str(tmp_path / "weak.yaml"), "--tasks", tasks(tmp_path, "a", "b"),
                     "--proposals", str(props), "--probe", "bench", "--claude", str(claude),
                     "--logs", str(tmp_path / "logs"), "--library", str(library), "--max-total-usd", "3",
                     "--allow-widen", "tools", "-o", str(tmp_path / "result.json")])


def test_b1_partial_input_probe_refusal_records_its_call_and_charge(tmp_path, fake, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    claude, argv_dir = fake
    # The launcher runs once, then is gone: task a is a real (fake) run at $0.01, task b does not start.
    claude.write_text(FAKE.format(python=sys.executable) + "os.unlink(sys.argv[0])\n")
    library = tmp_path / "lib.jsonl"
    assert _improve_bench(tmp_path, claude, library) == 1
    err = capsys.readouterr().err
    assert "did not start" in err and len(list(argv_dir.iterdir())) == 1
    rows = [json.loads(line) for line in library.read_text().splitlines()]
    refused = [r for r in rows if r["kind"] == "run-refused"]
    assert len(refused) == 1 and refused[0]["model_calls"] == 1
    assert refused[0]["spent_usd"] == pytest.approx(0.01)
    assert "1 model calls" in err and "$0.0100" in err


def test_b1_control_a_launcher_that_keeps_starting_completes_with_its_totals(tmp_path, fake, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    claude, _ = fake
    library = tmp_path / "lib.jsonl"
    assert _improve_bench(tmp_path, claude, library) == 0
    run = next(json.loads(line) for line in library.read_text().splitlines() if json.loads(line)["kind"] == "run")
    assert run["model_calls"] == 4 and run["spent_usd"] == pytest.approx(0.04)


# --- B2: the wrapper reports whether it reached the CLI; stderr and exit codes waive nothing ---------------------

NO_RESULT = "#!/bin/sh\necho started > \"$FAKE_STARTED\"\nexit 3\n"
MIMIC = "#!/bin/sh\necho started > \"$FAKE_STARTED\"\necho 'sandbox-exec: refused, honest' >&2\nexit 1\n"


def _wrapped(tmp_path, monkeypatch, claude):
    seatbelt_standin(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_STARTED", str(tmp_path / "started"))
    return bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"),
                       max_total_usd=5.0)


def _script(tmp_path, body):
    path = tmp_path / "cli"
    path.write_text(body)
    path.chmod(0o755)
    return path


def test_b2_a_missing_wrapped_cli_did_not_start_and_is_not_charged(tmp_path, monkeypatch):
    result = _wrapped(tmp_path, monkeypatch, tmp_path / "no-cli")
    row = result["results"][0]["tasks"][0]
    assert row["started"] is False and "did not start" in row["reason"], row
    assert result["model_calls"] == 0 and result["spent_usd"] == 0


def test_b2_a_wrapped_cli_that_starts_and_exits_without_a_result_is_charged_its_budget(tmp_path, monkeypatch):
    result = _wrapped(tmp_path, monkeypatch, _script(tmp_path, NO_RESULT))
    row = result["results"][0]["tasks"][0]
    assert (tmp_path / "started").exists() and row["status"] == "ran" and row.get("started") is not False
    assert result["model_calls"] == 1 and result["spent_usd"] == 0.5


def test_b2_a_started_cli_that_imitates_the_layer_refusal_is_still_charged(tmp_path, monkeypatch):
    # Known-negative for the old rule: empty stdout, a non-zero exit and a "sandbox-exec:" first stderr line used to
    # waive the charge. The CLI did start, so the run counts at its whole budget.
    result = _wrapped(tmp_path, monkeypatch, _script(tmp_path, MIMIC))
    row = result["results"][0]["tasks"][0]
    assert (tmp_path / "started").exists() and row["status"] == "ran", row
    assert result["model_calls"] == 1 and result["spent_usd"] == 0.5


@pytest.mark.skipif(sys.platform == 'darwin', reason='the Landlock helper is Linux only (os.O_PATH)')
def test_b2_the_landlock_helper_reports_exec_failure_and_refusal_on_its_launch_pipe(tmp_path, monkeypatch):
    from ritma import landlock_exec
    from test_d7_layer2 import FakeLibc

    def missing(exe, argv):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(landlock_exec.os, "execvp", missing)
    r, w = os.pipe()
    with pytest.raises(SystemExit):
        landlock_exec.run({"read": [str(tmp_path)], "write": [str(tmp_path)]}, ["no-cli"], libc=FakeLibc(None),
                          launch_fd=w)
    os.close(w)
    assert bench._launch_report(os.read(r, 200)) == ("not-started", "No such file or directory")
    os.close(r)
    r, w = os.pipe()
    with pytest.raises(SystemExit) as raised:
        landlock_exec.run({"read": [str(tmp_path)]}, ["true"], libc=FakeLibc(landlock_exec.CREATE_RULESET), launch_fd=w)
    os.close(w)
    assert raised.value.code == 126 and bench._launch_report(os.read(r, 200))[0] == "refused"
    os.close(r)
    # control: a helper that reached exec reports started; anything else is unknown, never a waiver
    assert bench._launch_report(b"S") == ("started", None)
    assert bench._launch_report(b"Sjunk")[0] == "unknown" and bench._launch_report(b"")[0] == "refused"


# --- B3: a library row the known-rejection lookup cannot use is refused through the readable refusal path --------

def _improve_fixture(library):
    return ["improve", str(ROOT / "examples/improve/harness.yaml"), "--tasks", str(ROOT / "examples/improve/tasks.json"),
            "--proposals", str(ROOT / "examples/improve/proposals"), "--allow-widen", "tools", "--library",
            str(library)]


def _rejected_row(**extra):
    text = (ROOT / "examples/improve/harness.yaml").read_text(encoding="utf-8")
    row = {"kind": "proposal", "status": "rejected", "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
           "tasks_sha256": fixtures.digest(fixtures.read_json(str(ROOT / "examples/improve/tasks.json"))),
           "mode": "echo-visible", "judge": "contains", "patch_sha256": "0" * 64, "id": "x"}
    return {**row, **extra}


def test_b3_a_matching_rejected_row_without_result_digest_is_a_readable_refusal(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    library = tmp_path / "lib.jsonl"
    body = (json.dumps(_rejected_row()) + "\n").encode()
    library.write_bytes(body)
    assert cli.main(_improve_fixture(library)) == 1
    err = capsys.readouterr().err
    assert "line 1" in err and "ritma runs show" in err
    assert library.read_bytes() == body
    assert cli.main(["runs", "list", "--json"]) == 0
    listing = json.loads(capsys.readouterr().out)
    assert [r["status"] for r in listing["runs"]] == ["refused"]


@pytest.mark.parametrize("bad", [{"patch_sha256": ["not", "hashable"]}, {"kind": ["proposal"]},
                                 {"result_sha256": 7}])
def test_b3_other_rows_the_lookup_would_trip_on_are_refused_too(tmp_path, monkeypatch, capsys, bad):
    monkeypatch.setenv("HOME", str(tmp_path))
    library = tmp_path / "lib.jsonl"
    library.write_text(json.dumps(_rejected_row(**{"result_sha256": "1" * 64, **bad})) + "\n")
    assert cli.main(_improve_fixture(library)) == 1
    assert "ritma runs show" in capsys.readouterr().err


def test_b3_control_a_complete_rejected_row_is_used_and_the_run_succeeds(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    library = tmp_path / "lib.jsonl"
    library.write_text(json.dumps(_rejected_row(result_sha256="1" * 64)) + "\n")
    assert cli.main(_improve_fixture(library)) == 0
    capsys.readouterr()
    assert len(library.read_text().splitlines()) > 1
