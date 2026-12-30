"""ritma improve --probe bench on codex: proposals probed on the fake codex under a run cap.

Codex reports no cost, so the probe takes --max-runs and refuses a spend cap. The fake codex
(test_bench_codex.FAKE) edits the workspace only when its developer instructions hold FAKE_WORD, so a
proposal that adds that word to the prompt gains every task. (A proposal may not widen the sandbox.)
No model is called.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ritma import bench, improve
from test_bench_codex import MANIFEST, fake, tasks  # noqa: F401 (fixture)

ROOT = Path(__file__).resolve().parent.parent
INPUT = MANIFEST.format(name="weak", tier="workspace_write")
WRITABLE = "prompt: {system: FIX-IT and run the tests.}\n"  # the gaining proposal; keeps the sandbox
PROMPT_ONLY = "prompt: {system: Be careful.}\n"


@pytest.fixture(autouse=True)
def _word(monkeypatch):
    monkeypatch.setenv("FAKE_WORD", "FIX-IT")


def probe(tmp_path, codex, max_runs=10, ids=("a", "b")):
    path = tasks(tmp_path, *ids)
    return bench.Probe(path, max_runs=max_runs, claude=str(codex), logs=str(tmp_path / "logs"), target="codex"), path


def test_the_probe_requires_max_runs_on_codex(tmp_path, fake):
    with pytest.raises(ValueError, match="^--max-runs: required with --probe bench on codex"):
        bench.Probe(tasks(tmp_path, "a"), claude=str(fake[0]), target="codex")


def test_the_probe_refuses_a_spend_cap_on_codex(tmp_path, fake):
    with pytest.raises(ValueError, match="^--max-total-usd: codex reports no cost"):
        bench.Probe(tasks(tmp_path, "a"), max_total_usd=3, max_runs=4, claude=str(fake[0]), target="codex")


@pytest.mark.parametrize("bad", [0, -1, True, 2.5])
def test_max_runs_must_be_a_positive_count(tmp_path, fake, bad):
    with pytest.raises(ValueError, match="^--max-runs: give a number of runs"):
        bench.Probe(tasks(tmp_path, "a"), max_runs=bad, claude=str(fake[0]), target="codex")


def test_codex_probe_returns_the_patch_that_gains(tmp_path, fake):
    codex, argv_dir = fake
    p, path = probe(tmp_path, codex)
    result = improve.improve(INPUT, None, [("writable", WRITABLE), ("prompt", PROMPT_ONLY)], probe=p,
                             tasks_sha256=bench.tasks_digest(path))
    rows = {r["id"]: r for r in result["proposals"]}
    assert rows["writable"]["status"] == "composed" and rows["prompt"]["status"] == "rejected"
    assert result["runtime"] == "codex" and result["target"] == "codex" and result["max_runs"] == 10
    assert result["score"] == {"input": 0.0, "patched": 1.0} and result["spent_usd"] == 0
    # input, writable, prompt: 3 probes of 2 tasks; composing the lone proposal reuses its probe.
    assert result["model_calls"] == 6 and len(list(argv_dir.iterdir())) == 6


def test_max_runs_skips_a_probe_that_would_go_over_and_launches_nothing_for_it(tmp_path, fake):
    codex, argv_dir = fake
    p, path = probe(tmp_path, codex, max_runs=4)
    result = improve.improve(INPUT, None, [("prompt", PROMPT_ONLY), ("writable", WRITABLE)], probe=p,
                             tasks_sha256=bench.tasks_digest(path))
    rows = {r["id"]: r for r in result["proposals"]}
    assert rows["prompt"]["status"] == "rejected"
    assert rows["writable"]["status"] == "skipped" and rows["writable"]["reason"] == \
        "--max-runs 4: ran 4, and this probe needs 2 more"
    runs = p.calls
    assert runs == 4 and len(list(argv_dir.iterdir())) == 4


def test_the_input_probe_over_max_runs_refuses_the_run(tmp_path, fake):
    codex, argv_dir = fake
    p, path = probe(tmp_path, codex, max_runs=1)
    with pytest.raises(ValueError, match="^the input's own probe: --max-runs 1"):
        improve.improve(INPUT, None, [("writable", WRITABLE)], probe=p, tasks_sha256=bench.tasks_digest(path))
    assert list(argv_dir.iterdir()) == []


def test_a_codex_probe_refuses_a_manifest_for_another_target(tmp_path, fake):
    p, path = probe(tmp_path, fake[0])
    with pytest.raises(ValueError, match="probes codex on a named task set; this manifest builds for claude-code"):
        improve.improve("name: c\nbase: claude-code\n", None, [("x", PROMPT_ONLY)], probe=p,
                        tasks_sha256=bench.tasks_digest(path))


def cli(tmp_path, codex, *extra):
    (tmp_path / "weak.yaml").write_text(INPUT)
    props = tmp_path / "proposals"
    props.mkdir(exist_ok=True)
    (props / "writable.yaml").write_text(WRITABLE)
    return subprocess.run([sys.executable, "-m", "ritma", "improve", str(tmp_path / "weak.yaml"), "--tasks",
                           tasks(tmp_path, "a"), "--proposals", str(props), "--probe", "bench",
                           "--logs", str(tmp_path / "logs"), "--library", str(tmp_path / "lib.jsonl"),
                           "-o", str(tmp_path / "result.json"), *extra],
                          capture_output=True, text=True, cwd=ROOT, env={**os.environ, "RITMA_CODEX": str(codex)})


def test_cli_codex_probe_refuses_without_max_runs_and_runs_nothing(tmp_path, fake):
    codex, argv_dir = fake
    proc = cli(tmp_path, codex)  # the target follows the manifest's base: codex
    assert proc.returncode == 1 and "--max-runs: required with --probe bench on codex" in proc.stderr
    assert list(argv_dir.iterdir()) == []


def test_cli_codex_probe_with_max_runs(tmp_path, fake):
    codex, _ = fake
    proc = cli(tmp_path, codex, "--base", "codex", "--max-runs", "4")
    assert proc.returncode == 0, proc.stderr
    assert "codex, 2 model calls, spent $0.0000 (reported no cost)" in proc.stderr and "patched 1.000" in proc.stderr
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["runtime"] == "codex" and result["max_runs"] == 4 and result["patch"]["prompt"]["system"].startswith("FIX-IT")
