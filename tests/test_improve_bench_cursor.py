"""ritma improve --probe bench on cursor: proposals probed on the fake cursor-agent under a run cap.

cursor-agent reports no cost, so the probe takes --max-runs and refuses a spend cap. The fake
(test_bench_cursor.FAKE) edits the workspace only when Write(**) is not denied, so a proposal that adds
the write tools gains every task. No model is called.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ritma import bench, improve
from test_bench_cursor import MANIFEST, READ_ONLY, fake, tasks  # noqa: F401 (fixture)

ROOT = Path(__file__).resolve().parent.parent
# The input is capable but its prompt lacks FAKE_WORD, so the fake does not fix; a prompt that holds the word
# gains (a proposal may not widen tools or the sandbox, so the gain is a prompt change).
INPUT = MANIFEST.format(name="weak", body="")
WRITABLE = "prompt: {system: FIX-IT and run the tests.}\n"
HALF = "tools: [{id: read_file}, {id: list_dir}, {id: grep}, {id: glob}, {id: write_file}, {id: bash}]\n"


@pytest.fixture(autouse=True)
def _word(monkeypatch):
    monkeypatch.setenv("FAKE_WORD", "FIX-IT")
HALF = "tools: [{id: read_file}, {id: list_dir}, {id: grep}, {id: glob}, {id: write_file}]\n"


def test_the_probe_requires_max_runs_on_cursor(tmp_path, fake):
    with pytest.raises(ValueError, match="^--max-runs: required with --probe bench on cursor"):
        bench.Probe(tasks(tmp_path, "a"), claude=str(fake[0]), target="cursor")


def test_the_probe_refuses_a_spend_cap_on_cursor(tmp_path, fake):
    with pytest.raises(ValueError, match="^--max-total-usd: cursor reports no cost"):
        bench.Probe(tasks(tmp_path, "a"), max_total_usd=1, max_runs=2, claude=str(fake[0]), target="cursor")


def test_cursor_probe_composes_the_patch_that_gains_and_refuses_one_cursor_cannot_express(tmp_path, fake):
    cursor, argv_dir = fake
    path = tasks(tmp_path, "a", "b")
    p = bench.Probe(path, max_runs=10, claude=str(cursor), logs=str(tmp_path / "logs"), target="cursor")
    result = improve.improve(INPUT, None, [("writable", WRITABLE), ("half", HALF)], probe=p,
                             tasks_sha256=bench.tasks_digest(path))
    rows = {r["id"]: r for r in result["proposals"]}
    assert rows["writable"]["status"] == "composed"
    # The target's own refusal, by name; nothing ran for it.
    assert rows["half"]["status"] == "refused" and "one Write(**) permission" in rows["half"]["reason"]
    assert result["runtime"] == "cursor" and result["score"] == {"input": 0.0, "patched": 1.0}
    assert result["model_calls"] == 4 and len(list(argv_dir.iterdir())) == 4


def test_max_runs_skips_the_probe_that_would_go_over(tmp_path, fake):
    cursor, argv_dir = fake
    path = tasks(tmp_path, "a", "b")
    p = bench.Probe(path, max_runs=3, claude=str(cursor), logs=str(tmp_path / "logs"), target="cursor")
    result = improve.improve(INPUT, None, [("writable", WRITABLE)], probe=p, tasks_sha256=bench.tasks_digest(path))
    assert result["proposals"][0]["status"] == "skipped" and "--max-runs 3: ran 2" in result["proposals"][0]["reason"]
    assert len(list(argv_dir.iterdir())) == 2


def test_cli_cursor_probe_refuses_without_max_runs_then_runs_with_it(tmp_path, fake):
    cursor, argv_dir = fake
    (tmp_path / "weak.yaml").write_text(INPUT)
    props = tmp_path / "proposals"
    props.mkdir()
    (props / "writable.yaml").write_text(WRITABLE)
    args = [sys.executable, "-m", "ritma", "improve", str(tmp_path / "weak.yaml"), "--tasks", tasks(tmp_path, "a"),
            "--proposals", str(props), "--probe", "bench", "--logs", str(tmp_path / "logs"),
            "--library", str(tmp_path / "lib.jsonl"), "-o", str(tmp_path / "result.json")]
    env = {**os.environ, "RITMA_CURSOR": str(cursor)}
    refused = subprocess.run(args, capture_output=True, text=True, cwd=ROOT, env=env)
    assert refused.returncode == 1 and "--max-runs: required with --probe bench on cursor" in refused.stderr
    assert list(argv_dir.iterdir()) == []
    ran = subprocess.run(args + ["--max-runs", "2"], capture_output=True, text=True, cwd=ROOT, env=env)
    assert ran.returncode == 0, ran.stderr
    assert "cursor, 2 model calls, spent $0.0000 (reported no cost)" in ran.stderr
    assert json.loads((tmp_path / "result.json").read_text())["max_runs"] == 2
