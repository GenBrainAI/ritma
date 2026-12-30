"""Spend-cap follow-ups.

A run's reported cost comes from the harness CLI's stream-json, where json.loads accepts NaN, Infinity and
negatives. A NaN charge makes the total NaN, and then no `spent > cap` comparison can trip again; a negative one
lowers the total. The charge must be the reported cost only when it is finite and >= 0, else the run's declared
budget (the proposer: MAX_USD). Probe and bench() refuse a non-finite cap from a library caller, and bench stops
before a run whose declared budget would take the total over the cap. No model is called (fake `claude`).
"""
import json
import math
import os
import subprocess
import sys

import pytest

from ritma import bench, proposer
from test_bench import ROOT, fake, manifest, tasks  # noqa: F401 (fixture)

BAD_COSTS = ["nan", "inf", "-1", "-0.3"]


# --- point 4: a non-finite or negative reported cost is charged the run's whole budget -----------------------------


@pytest.mark.parametrize("cost", BAD_COSTS)
def test_bench_charges_the_budget_for_a_bad_reported_cost(tmp_path, fake, monkeypatch, cost):
    claude, argv_dir = fake
    monkeypatch.setenv("FAKE_COST", cost)
    result = bench.bench([manifest()], tasks(tmp_path, "a", "b", "c"), claude=str(claude),
                         logs=str(tmp_path / "logs"), max_total_usd=1.0)
    rows = result["results"][0]["tasks"]
    # Each run is charged its declared budget (0.5), so the cap of 1.0 admits two runs and the third is skipped.
    assert [r["status"] for r in rows] == ["ran", "ran", "skipped"], [r["status"] for r in rows]
    assert result["spent_usd"] == 1.0 and result["model_calls"] == 2
    assert len(list(argv_dir.iterdir())) == 2
    assert all(r["charged_usd"] == 0.5 for r in rows[:2])


@pytest.mark.parametrize("cost", BAD_COSTS)
def test_a_bad_reported_cost_never_enters_the_result_as_cost(tmp_path, fake, monkeypatch, cost):
    claude, _ = fake
    monkeypatch.setenv("FAKE_COST", cost)
    result = bench.bench([manifest()], tasks(tmp_path, "a"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["cost_usd"] is None
    json.dumps(result, allow_nan=False)  # the result file is valid JSON: no NaN or Infinity in it


def test_control_a_good_reported_cost_is_charged_as_reported(tmp_path, fake, monkeypatch):
    claude, _ = fake
    monkeypatch.setenv("FAKE_COST", "0.2")
    result = bench.bench([manifest()], tasks(tmp_path, "a", "b"), claude=str(claude),
                         logs=str(tmp_path / "logs"), max_total_usd=5.0)
    assert [r["charged_usd"] for r in result["results"][0]["tasks"]] == [0.2, 0.2]
    assert result["spent_usd"] == 0.4


@pytest.mark.parametrize("cost", BAD_COSTS)
def test_probe_charges_the_budget_for_a_bad_reported_cost(tmp_path, fake, monkeypatch, cost):
    claude, _ = fake
    monkeypatch.setenv("FAKE_COST", cost)
    probe = bench.Probe(tasks(tmp_path, "a", "b"), max_total_usd=1.0, claude=str(claude), logs=str(tmp_path / "l"))
    from ritma.loader import load
    data, errors = load(manifest()[1])
    assert not errors
    probe(data, "one")
    assert probe.spent == 1.0  # 2 tasks x the 0.5 budget
    with pytest.raises(bench.OverBudget):  # and the cap still trips: the next probe's worst case does not fit
        probe({**data, "name": "two"}, "two")


FAKE_PROPOSER = """#!{python}
import json, os
cost = os.environ["FAKE_PROPOSER_COST"]
print(json.dumps({{"type": "system", "subtype": "init", "tools": []}}))
print('{{"type": "result", "subtype": "success", "is_error": false, "num_turns": 1, "result": "", '
      '"total_cost_usd": ' + cost + ', "usage": {{"input_tokens": 5, "output_tokens": 5}}}}')
"""


class _Ledger:
    def __init__(self, cap):
        self.spent, self.cap = 0.0, cap

    def charge(self, usd):
        self.spent += usd


@pytest.mark.parametrize("cost", ["NaN", "Infinity", "-Infinity", "-1", "-0.05"])
def test_proposer_charges_max_usd_for_a_bad_reported_cost(tmp_path, monkeypatch, cost):
    path = tmp_path / "proposer-claude"
    path.write_text(FAKE_PROPOSER.format(python=sys.executable))
    path.chmod(0o755)
    monkeypatch.setenv("FAKE_PROPOSER_COST", cost)
    ledger = _Ledger(1.0)
    prop = proposer.Proposer(str(path), tmp_path / "logs", bench.child_env(), ledger)
    assert prop("context", 1, 1) == []
    assert ledger.spent == proposer.MAX_USD and prop.runs[0]["charged_usd"] == proposer.MAX_USD


def test_control_proposer_charges_a_good_reported_cost(tmp_path, monkeypatch):
    path = tmp_path / "proposer-claude"
    path.write_text(FAKE_PROPOSER.format(python=sys.executable))
    path.chmod(0o755)
    monkeypatch.setenv("FAKE_PROPOSER_COST", "0.01")
    ledger = _Ledger(1.0)
    proposer.Proposer(str(path), tmp_path / "logs", bench.child_env(), ledger)("context", 1, 1)
    assert ledger.spent == 0.01


# --- point 1: a library caller cannot pass a non-finite cap -------------------------------------------------------


@pytest.mark.parametrize("cap", [math.nan, math.inf, -math.inf, 0, -1.0])
def test_probe_refuses_a_cap_that_is_not_finite_and_above_0(tmp_path, fake, cap):
    claude, argv_dir = fake
    with pytest.raises(ValueError, match=r"^--max-total-usd: "):
        bench.Probe(tasks(tmp_path, "a"), max_total_usd=cap, claude=str(claude), logs=str(tmp_path / "logs"))
    assert list(argv_dir.iterdir()) == []


@pytest.mark.parametrize("cap", [math.nan, math.inf, -math.inf, 0, -1.0, True])
def test_bench_refuses_a_cap_that_is_not_finite_and_above_0_before_any_run(tmp_path, fake, cap):
    claude, argv_dir = fake
    with pytest.raises(ValueError, match=r"^--max-total-usd: "):
        bench.bench([manifest()], tasks(tmp_path, "a"), claude=str(claude), logs=str(tmp_path / "logs"),
                    max_total_usd=cap)
    assert list(argv_dir.iterdir()) == [] and not (tmp_path / "logs").exists()


def test_control_bench_without_a_cap_still_runs(tmp_path, fake):
    claude, argv_dir = fake
    result = bench.bench([manifest()], tasks(tmp_path, "a"), claude=str(claude), logs=str(tmp_path / "logs"))
    assert result["model_calls"] == 1 and len(list(argv_dir.iterdir())) == 1


# --- point 2: bench plans each run against its declared budget, before it starts ----------------------------------


def test_bench_skips_a_run_whose_budget_would_take_spend_over_the_cap(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    monkeypatch.setenv("FAKE_COST", "0.4")
    # Budget 0.5, cap 0.5: the first run fits exactly; after it (spent 0.4) the next one's 0.5 does not.
    result = bench.bench([manifest()], tasks(tmp_path, "a", "b", "c"), claude=str(claude),
                         logs=str(tmp_path / "logs"), max_total_usd=0.5)
    rows = result["results"][0]["tasks"]
    assert [r["status"] for r in rows] == ["ran", "skipped", "skipped"]
    assert result["model_calls"] == 1 and len(list(argv_dir.iterdir())) == 1
    assert "budget" in rows[1]["reason"] and "--max-total-usd 0.5" in rows[1]["reason"]


def test_bench_launches_nothing_when_one_run_budget_exceeds_the_cap(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    result = bench.bench([manifest()], tasks(tmp_path, "a"), claude=str(claude), logs=str(tmp_path / "logs"),
                         max_total_usd=0.49)
    assert [r["status"] for r in result["results"][0]["tasks"]] == ["skipped"]
    assert result["model_calls"] == 0 and list(argv_dir.iterdir()) == []


NO_BUDGET = """\
name: nobudget
base: minimal
model: {adapter: anthropic, route: claude-haiku-4-5}
tools: [{id: read_file}, {id: edit_file}]
stop_rule: {max_steps: 5, max_seconds: 60}
"""


# --- point 3: a cap bench cannot plan is refused before any run ------------------
# With no per-run budget, a run whose cost is unknown (NaN, inf, negative, or killed with no result event) is charged
# 0, so the spend never reaches the cap: all 5 runs would launch under $0.50. So bench() refuses a cap
# without model.budget.max_usd, as Probe does, and a cap on a target that reports no cost.

NO_RESULT = "killed"     # FAKE_RESULTS=0: the run ends with no result event, as a killed run does


@pytest.mark.parametrize("cost", ["0.25", "nan", "inf", "-1", NO_RESULT])
def test_bench_refuses_a_cap_without_a_declared_budget_before_any_run(tmp_path, fake, monkeypatch, cost):
    claude, argv_dir = fake
    if cost == NO_RESULT:
        monkeypatch.setenv("FAKE_RESULTS", "0")
    else:
        monkeypatch.setenv("FAKE_COST", cost)
    with pytest.raises(ValueError, match=r"model\.budget\.max_usd"):
        bench.bench([("nobudget.yaml", NO_BUDGET)], tasks(tmp_path, "a", "b", "c", "d", "e"), claude=str(claude),
                    logs=str(tmp_path / "logs"), max_total_usd=0.5)
    assert len(list(argv_dir.iterdir())) == 0, "a run launched"
    assert not (tmp_path / "logs").exists()


def test_cli_bench_refuses_a_cap_without_a_declared_budget(tmp_path, fake):
    claude, argv_dir = fake
    (tmp_path / "nobudget.yaml").write_text(NO_BUDGET)
    proc = subprocess.run([sys.executable, "-m", "ritma", "bench", str(tmp_path / "nobudget.yaml"), "--tasks",
                           tasks(tmp_path, "a", "b"), "--claude", str(claude), "--logs", str(tmp_path / "logs"),
                           "--max-total-usd", "0.5"], capture_output=True, text=True, cwd=ROOT, env=os.environ)
    assert proc.returncode == 1 and "model.budget.max_usd" in proc.stderr, (proc.returncode, proc.stderr)
    assert len(list(argv_dir.iterdir())) == 0


def test_control_a_manifest_without_a_budget_still_runs_without_a_cap(tmp_path, fake):
    claude, argv_dir = fake
    result = bench.bench([("nobudget.yaml", NO_BUDGET)], tasks(tmp_path, "a", "b"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    assert result["model_calls"] == 2 and len(list(argv_dir.iterdir())) == 2


@pytest.mark.parametrize("target", sorted(bench.UNMETERED))
def test_bench_refuses_a_cap_on_a_target_that_reports_no_cost(tmp_path, fake, target):
    claude, argv_dir = fake
    with pytest.raises(ValueError, match="reports no cost"):
        bench.bench([manifest()], tasks(tmp_path, "a"), claude=str(claude), logs=str(tmp_path / "logs"),
                    max_total_usd=1.0, target=target)
    assert len(list(argv_dir.iterdir())) == 0 and not (tmp_path / "logs").exists()
