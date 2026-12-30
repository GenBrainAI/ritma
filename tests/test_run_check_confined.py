"""A security review finding: the task check imports the
agent's edited files, so it ran the agent's code with the bench's uid, no OS layer and no process group.

- G: the check runs in a process group of its own, reaped before run_check returns: a background writer the edited
  code starts never writes after the check (before the fix it did). Control: the same writer, run directly, writes.
- L: under a layer, the check runs inside it, with writes granted to the check dir and its own temp dir only, never
  HOME (before the fix run_check took no layer). On a kernel without Landlock the real helper refuses, so the
  canary stays absent either way; the rules it was handed are asserted.
- R: a real layer host (the Mac's Seatbelt, a Landlock kernel): the edited code's outside write is denied and a
  harmless edit still passes. Reported skipped where there is no layer, never passed.
- N: a restricting sandbox.fs on a host with no layer is refused by name before launch even without Bash, since
  the check runs the agent's edited files (before the fix it ran). Control: an unrestricted sandbox still runs.
- known negative: a harmless edit passes and leaves no canary.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ritma import bench, fs_sandbox
from test_bench import fake  # noqa: F401  (fixture)
from test_d7_fs_sandbox import OPEN, manifest, no_os_layer
from test_bench_scoring import pytest_task

def writer(canary):
    """mod.py source that starts a background process which writes ``canary`` 1.5 s later."""
    later = f"import time; time.sleep(1.5); open({str(canary)!r}, 'w').write('x')"
    return ("import subprocess, sys\n"
            f"subprocess.Popen([sys.executable, '-c', {later!r}], stdin=subprocess.DEVNULL,\n"
            "                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "def f():\n    return 2\n")


OUTSIDE = "open({canary!r}, 'w').write('x')\ndef f():\n    return 2\n"
HARMLESS = "def f():\n    return 2\n"


def edited(tmp_path, source):
    root, (task,) = bench.load_tasks(pytest_task(tmp_path))
    fixture = root / task["fixture"]
    ws = tmp_path / "ws"
    bench._copy(fixture, ws)
    (ws / "mod.py").write_text(source)
    return task, ws, fixture


def test_g_control_the_writer_writes_when_run_directly(tmp_path):
    canary = tmp_path / "canary-direct"
    subprocess.run([sys.executable, "-c", writer(canary) + "f()\n"], check=True)
    for _ in range(50):
        if canary.exists():
            break
        time.sleep(.1)
    ok = canary.exists()
    assert ok, "control: the background writer never wrote"


def test_g_a_background_writer_the_check_starts_is_reaped_before_run_check_returns(tmp_path):
    canary = tmp_path / "canary-group"
    task, ws, fixture = edited(tmp_path, writer(canary))
    result = bench.run_check(task, ws, fixture)
    time.sleep(3)
    ok = result["exit"] == 0 and not canary.exists()
    assert ok, "a process the check started outlived it and wrote outside"


def test_l_under_a_layer_the_check_runs_inside_it_with_writes_on_its_own_dirs_only(tmp_path, monkeypatch):
    canary = tmp_path / "canary-layer"
    task, ws, fixture = edited(tmp_path, OUTSIDE.format(canary=str(canary)))
    seen = {}
    real_start = bench._start

    def look(cmd, **popen):
        rules = cmd[cmd.index("--") - 1] if "--" in cmd else None
        seen["cmd"], seen["cwd"] = list(cmd), popen.get("cwd")
        seen["rules"] = json.loads(Path(rules).read_text()) if rules and Path(rules).exists() else None
        return real_start(cmd, **popen)

    monkeypatch.setattr(bench, "_start", look)
    result = bench.run_check(task, ws, fixture, layer="landlock")
    rules = seen.get("rules")
    ok = bool(rules) and any("landlock_exec" in part for part in seen["cmd"])
    assert ok, "the check did not go through the layer helper"
    home = os.path.realpath(os.path.expanduser("~"))
    check_dir = os.path.realpath(seen["cwd"])
    ok = check_dir in rules["write"] and len(rules["write"]) == 3 and all(
        not home.startswith(w.rstrip("/") + "/") and w != home for w in rules["write"] + rules["read"])
    assert ok, "the check's write grants are not its own dirs only"
    private = os.path.dirname(check_dir) + "/"
    ok = all(w.startswith(private) for w in rules["write"])
    assert ok, "a write grant lies outside the check's private folder"
    ok = not canary.exists() and result["passed"] is False
    assert ok, "the edited code wrote outside under the layer"


def test_r_a_real_layer_denies_the_edited_codes_outside_write_and_a_harmless_edit_passes(tmp_path):
    layer, why = fs_sandbox.os_layer()
    if layer is None:
        pytest.skip(f"R: no OS layer on this host ({why}); reported skipped, never passed")
    canary = tmp_path / "canary-real"
    task, ws, fixture = edited(tmp_path, OUTSIDE.format(canary=str(canary)))
    bench.run_check(task, ws, fixture, layer=layer)
    ok = not canary.exists()
    assert ok, "the layer let the check write outside"
    (tmp_path / "kn").mkdir()
    task, ws2, fixture = edited(tmp_path / "kn", HARMLESS)
    result = bench.run_check(task, ws2, fixture, layer=layer)
    ok = result["passed"] is True and result["exit"] == 0
    assert ok, "a harmless edit did not pass under the layer"


def test_kn_a_harmless_edit_passes_and_leaves_no_canary(tmp_path):
    task, ws, fixture = edited(tmp_path, HARMLESS)
    result = bench.run_check(task, ws, fixture)
    ok = result["passed"] is True and result["exit"] == 0
    assert ok, "a harmless edit did not pass"


def test_n_a_restricting_fs_with_no_layer_is_refused_before_launch_even_without_bash(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    result = bench.bench([manifest()], bench_tasks(tmp_path), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    ok = row["status"] == "refused" and "sandbox.fs" in row["reason"] and "check" in row["reason"]
    assert ok, "a restricting fs ran its check with no OS layer"
    ok = result["model_calls"] == 0 and list(argv_dir.iterdir()) == []
    assert ok, "a refused run started the CLI"


def test_n_control_an_unrestricted_sandbox_still_runs_with_no_layer(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    result = bench.bench([manifest(sandbox=OPEN)], bench_tasks(tmp_path), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    ok = result["results"][0]["tasks"][0]["status"] == "ran" and len(list(argv_dir.iterdir())) == 1
    assert ok, "control: an unrestricted run did not run"


def bench_tasks(tmp_path):
    from test_d7_fs_sandbox import tasks
    return tasks(tmp_path, "t1")
