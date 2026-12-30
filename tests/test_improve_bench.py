"""ritma improve --probe bench: proposals probed on headless Claude Code under a total spend cap.

The fake claude (test_bench.FAKE) edits the workspace only when the run offers Edit or Write, so a
proposal that adds edit_file gains every task and one that only rewrites the prompt gains none. No model is called.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ritma import bench, improve
from test_bench import MANIFEST, fake, tasks  # noqa: F401 (fixture)

ROOT = Path(__file__).resolve().parent.parent
INPUT = MANIFEST.format(name="weak", tools="[{id: read_file}]", seconds=60)
ADD_EDIT = "tools: [{id: read_file}, {id: edit_file}]\n"
PROMPT_ONLY = "prompt: {system: Be careful.}\n"


def probe(tmp_path, claude, cap=5.0):
    path = str(tmp_path / "tasks.yaml") if (tmp_path / "tasks.yaml").exists() else tasks(tmp_path, "a", "b")
    return bench.Probe(path, max_total_usd=cap, claude=str(claude), logs=str(tmp_path / "logs")), path


def run(tmp_path, claude, proposals, cap=5.0, library=()):
    p, path = probe(tmp_path, claude, cap)
    return improve.improve(INPUT, None, proposals, probe=p, tasks_sha256=bench.tasks_digest(path), library=library,
                           allow_widen=("tools",)), p


def by_id(result):
    return {r["id"]: r for r in result["proposals"]}


def test_bench_probe_returns_the_patch_that_gains_and_rejects_the_one_that_does_not(tmp_path, fake):
    claude, argv_dir = fake
    result, p = run(tmp_path, claude, [("add-edit", ADD_EDIT), ("prompt", PROMPT_ONLY), ("code", "hooks: [{run: x}]\n")])
    rows = by_id(result)
    assert rows["add-edit"]["status"] == "composed" and rows["add-edit"]["gained"] == ["a", "b"]
    assert rows["prompt"]["status"] == "rejected" and rows["prompt"]["reason"] == "gains no task"
    assert rows["code"]["status"] == "refused"  # never probed
    assert result["patch"] == {"tools": [{"id": "read_file"}, {"id": "edit_file"}]}
    assert result["score"] == {"input": 0.0, "patched": 1.0} and result["runtime"] == "claude-code"
    # input, add-edit, prompt: 3 probes of 2 tasks. Composing the lone proposal reuses its own probe.
    assert result["model_calls"] == 6 == len(list(argv_dir.iterdir())) and result["spent_usd"] == pytest.approx(0.06)
    assert [x["probe"] for x in result["probes"]] == ["input", "add-edit", "prompt"]


def test_a_probe_whose_worst_case_is_over_the_cap_is_not_launched(tmp_path, fake):
    # known negative: 2 tasks at $0.50 each is a $1 worst case: with $1.01 the input runs ($0.02), then nothing more does.
    claude, argv_dir = fake
    result, _ = run(tmp_path, claude, [("add-edit", ADD_EDIT), ("prompt", PROMPT_ONLY)], cap=1.01)
    rows = by_id(result)
    assert rows["add-edit"]["status"] == rows["prompt"]["status"] == "skipped"
    assert "--max-total-usd 1.01" in rows["add-edit"]["reason"] and result["patch"] is None
    assert result["model_calls"] == 2 == len(list(argv_dir.iterdir()))


def test_input_probe_over_the_cap_refuses_the_run_before_any_model_call(tmp_path, fake):
    claude, argv_dir = fake
    with pytest.raises(ValueError, match="the input's own probe: --max-total-usd 0.9"):
        run(tmp_path, claude, [("add-edit", ADD_EDIT)], cap=0.9)
    assert list(argv_dir.iterdir()) == []


def test_manifest_without_a_run_budget_is_refused_naming_the_field(tmp_path, fake):
    claude, argv_dir = fake
    p, path = probe(tmp_path, claude)
    text = INPUT.replace(", budget: {max_usd: 0.5}", "")
    with pytest.raises(ValueError, match=r"^the input's own probe|model.budget.max_usd"):
        improve.improve(text, None, [("add-edit", ADD_EDIT)], probe=p, tasks_sha256=bench.tasks_digest(path),
                        allow_widen=("tools",))
    assert list(argv_dir.iterdir()) == []


def test_task_whose_check_passes_untouched_refuses_the_probe(tmp_path, fake):
    claude, argv_dir = fake
    path = tasks(tmp_path, "done", fixed=True)
    with pytest.raises(ValueError, match="task done: check passes on the untouched fixture"):
        bench.Probe(path, max_total_usd=5, claude=str(claude), logs=str(tmp_path / "logs"))
    assert list(argv_dir.iterdir()) == []


def test_known_rejected_patch_is_not_probed_again(tmp_path, fake):
    claude, argv_dir = fake
    first, _ = run(tmp_path, claude, [("prompt", PROMPT_ONLY)])
    library = improve._lessons(first)
    for entry in argv_dir.iterdir():
        entry.unlink()
    second, _ = run(tmp_path, claude, [("prompt", PROMPT_ONLY)], library=library)
    assert by_id(second)["prompt"]["status"] == "known-rejected"
    assert second["model_calls"] == 2 == len(list(argv_dir.iterdir()))  # the input's probe only


def test_changed_fixture_is_a_different_task_set(tmp_path):
    path = tasks(tmp_path, "a")
    before = bench.tasks_digest(path)
    (tmp_path / "fixtures" / "a" / "mod.py").write_text("def f():\n    return 3\n")
    assert bench.tasks_digest(path) != before


def cli(tmp_path, claude, *extra):
    (tmp_path / "weak.yaml").write_text(INPUT)
    props = tmp_path / "proposals"
    props.mkdir(exist_ok=True)
    (props / "add-edit.yaml").write_text(ADD_EDIT)
    return subprocess.run([sys.executable, "-m", "ritma", "improve", str(tmp_path / "weak.yaml"), "--tasks",
                           tasks(tmp_path, "a"), "--proposals", str(props), "--probe", "bench", "--claude", str(claude),
                           "--logs", str(tmp_path / "logs"), "--library", str(tmp_path / "lib.jsonl"),
                           "-o", str(tmp_path / "result.json"), "--allow-widen", "tools", *extra],
                          capture_output=True, text=True, cwd=ROOT, env=os.environ)


def test_cli_bench_probe_refuses_without_a_total_cap(tmp_path, fake):
    claude, argv_dir = fake
    proc = cli(tmp_path, claude)
    assert proc.returncode == 1 and "--max-total-usd: required with --probe bench" in proc.stderr
    assert list(argv_dir.iterdir()) == []


def test_cli_bench_probe_then_accept(tmp_path, fake):
    claude, _ = fake
    proc = cli(tmp_path, claude, "--max-total-usd", "3")
    assert proc.returncode == 0, proc.stderr
    assert "claude-code, 2 model calls" in proc.stderr and "patched 1.000" in proc.stderr
    accept = subprocess.run([sys.executable, "-m", "ritma", "improve-accept", str(tmp_path / "weak.yaml"),
                             str(tmp_path / "result.json"), "--library", str(tmp_path / "lib.jsonl")],
                            capture_output=True, text=True, cwd=ROOT)
    assert accept.returncode == 0, accept.stderr
    assert "edit_file" in (tmp_path / "weak.yaml").read_text()
    run_row = next(json.loads(line) for line in (tmp_path / "lib.jsonl").read_text().splitlines()
                   if json.loads(line)["kind"] == "run")
    assert run_row["model_calls"] == 2 and run_row["spent_usd"] == pytest.approx(0.02)
