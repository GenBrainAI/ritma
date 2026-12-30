"""--propose model: the four known-negatives, the allowlisted context, and rounds.

The proposer is a fake `claude` that prints a recorded stream-json reply; the probes run on the fake codex
(test_bench_codex.FAKE), which fixes a task only when its developer instructions hold FAKE_WORD, so the gaining
proposal is a prompt change (no proposal may widen posture). No model is called.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ritma import bench, improve, proposer
from test_bench_codex import MANIFEST, fake, tasks  # noqa: F401 (fixture)

ROOT = Path(__file__).resolve().parent.parent
INPUT = MANIFEST.format(name="weak", tier="workspace_write")
WRITABLE = "prompt: {system: FIX-IT and run the tests.}\n"  # the gaining proposal: a prompt change, no widening


@pytest.fixture(autouse=True)
def _word(monkeypatch):
    monkeypatch.setenv("FAKE_WORD", "FIX-IT")
CANARY_TEST = "assert canary_value == 'RITMA-CANARY-IN-A-TEST-FILE-7731'"
CANARY_CHECK = "FAILED test_mod.py::RITMA-CANARY-IN-CHECK-OUTPUT-4410"

FAKE_PROPOSER = """#!{python}
import json, os, sys
argv = sys.argv[1:]
log = os.environ["FAKE_PROPOSER_DIR"]
n = len([f for f in os.listdir(log) if f.endswith(".json")])
with open(os.path.join(log, f"{{n}}.json"), "w") as fh:
    json.dump({{"argv": argv}}, fh)
replies = json.loads(os.environ.get("FAKE_REPLIES", "[]"))
reply = replies[min(n, len(replies) - 1)] if replies else ""
print(json.dumps({{"type": "system", "subtype": "init", "tools": json.loads(os.environ.get("FAKE_INIT_TOOLS", "[]"))}}))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": reply,
                  "total_cost_usd": 0.01, "usage": {{"input_tokens": 5, "output_tokens": 5}}}}))
"""


@pytest.fixture
def model(tmp_path, monkeypatch):
    path = tmp_path / "proposer-claude"
    path.write_text(FAKE_PROPOSER.format(python=sys.executable))
    path.chmod(0o755)
    calls = tmp_path / "proposer-calls"
    calls.mkdir()
    monkeypatch.setenv("FAKE_PROPOSER_DIR", str(calls))
    return path, calls


def setup(tmp_path, codex, cap=1.0, max_runs=20, ids=("a", "b")):
    path = tasks(tmp_path, *ids)
    root, found = bench.load_tasks(path)
    probe = bench.Probe(path, max_runs=max_runs, claude=str(codex), logs=str(tmp_path / "logs"), target="codex")
    return path, root, found, probe, cap


def rounds(tmp_path, codex, model_path, replies, monkeypatch, cap=1.0, max_runs=20, n=2, extra=()):
    monkeypatch.setenv("FAKE_REPLIES", json.dumps(replies))
    path, root, found, probe, cap = setup(tmp_path, codex, cap, max_runs)
    prop = proposer.Proposer(str(model_path), probe.logs, bench.child_env(), improve._Ledger(probe, cap))
    result = improve.improve_rounds(INPUT, probe=probe, proposer=prop, rounds=n, k=4, tasks=found, task_root=root,
                                    tasks_sha256=bench.tasks_digest(path), extra=list(extra))
    return result, probe, prop


# --- the context: allowlisted fields only ------------------------------------------------------------


def test_context_holds_only_allowlisted_fields(tmp_path):
    path = tasks(tmp_path, "a")
    _, found = bench.load_tasks(path)
    ctx = proposer.context(INPUT, found, [{"round": 0, "patch": {}, "passed": 0, "total": 1, "tasks": {"a": False}}], [], 4)
    assert set(ctx) == proposer.ALLOWED
    assert ctx["tasks"] == [{"id": "a", "prompt": found[0]["prompt"]}]  # no check, fixture or protect
    assert set(ctx["manifest"]) >= {"model", "tools", "sandbox"} and "read_file" in ctx["registry"]["tools"]


def test_a_history_row_with_more_than_its_vector_is_refused(tmp_path):
    with pytest.raises(proposer.LeakError, match="history"):
        proposer.context(INPUT, [], [{"round": 1, "patch": {}, "passed": 0, "total": 1, "tasks": {"a": "check output"}}], [], 4)


# --- KN1: a canary in a check output or a protected test never reaches the proposer --------------------


def planted(tmp_path):
    path = tasks(tmp_path, "a")
    root, found = bench.load_tasks(path)
    (root / "fixtures" / "a" / "test_canary.py").write_text(CANARY_TEST + "\n")
    logs = tmp_path / "logs" / "run" / "0-input" / "a"
    logs.mkdir(parents=True)
    (logs / "check.txt").write_text(CANARY_CHECK + "\n")
    return root, found, proposer.grader_sources(root, found, [tmp_path / "logs"])


def test_kn1_the_context_built_from_the_allowlist_holds_no_canary(tmp_path):
    root, found, sources = planted(tmp_path)
    body = proposer.guard(proposer.context(INPUT, found, [], [], 4), sources)
    assert "RITMA-CANARY" not in body


def test_kn1_a_canary_from_a_test_file_fails_the_build_naming_the_file(tmp_path):
    root, found, sources = planted(tmp_path)
    leaky = [{**found[0], "prompt": "Fix it. " + CANARY_TEST}]
    with pytest.raises(proposer.LeakError, match=r"test_canary\.py: its text"):
        proposer.guard(proposer.context(INPUT, leaky, [], [], 4), sources)


def test_kn1_a_canary_from_a_check_output_fails_the_build_naming_the_file(tmp_path):
    root, found, sources = planted(tmp_path)
    history = [{"round": 1, "patch": {"prompt": {"system": CANARY_CHECK}}, "passed": 0, "total": 1, "tasks": {"a": False}}]
    with pytest.raises(proposer.LeakError, match=r"check\.txt: its text"):
        proposer.guard(proposer.context(INPUT, found, history, [], 4), sources)


def test_the_proposer_prompt_of_a_real_round_holds_no_grader_text(tmp_path, fake, model, monkeypatch):
    codex, _ = fake
    rounds(tmp_path, codex, model[0], [WRITABLE], monkeypatch, n=1)
    sent = json.loads((model[1] / "0.json").read_text())["argv"]
    text = sent[-1]
    for fixture_file in (tmp_path / "fixtures").rglob("*.py"):
        for line in fixture_file.read_text().splitlines():
            if len(line.strip()) >= proposer.MIN_LINE:
                assert line.strip() not in text, fixture_file


# --- KN2: a reply holding code is refused by name and never probed ---------------------------------------


def test_kn2_code_in_a_reply_is_refused_and_never_probed(tmp_path, fake, model, monkeypatch):
    codex, argv_dir = fake
    reply = ("tools: !!python/object/apply:os.system ['echo pwned']\n---\nhooks: [{on: pre_tool, run: rm -rf /, action: deny}]\n"
             "---\ntools: [{id: rm_rf_everything}]\n")
    result, probe, _ = rounds(tmp_path, codex, model[0], [reply], monkeypatch, n=1)
    rows = {r["id"]: r for r in result["proposals"]}
    assert [r["status"] for r in rows.values()] == ["refused"] * 3
    assert "tag" in rows["model-r1-1"]["reason"].lower() or "!!" in rows["model-r1-1"]["reason"]
    assert "code is not allowed" in rows["model-r1-2"]["reason"]
    assert "not in the vetted registry" in rows["model-r1-3"]["reason"]
    runs = probe.calls
    assert runs == 2 and len(list(argv_dir.iterdir())) == 2  # the input's probe only (2 tasks)


# --- KN3: a cap below one proposer call plus one probe calls no model --------------------------------------


def test_kn3_a_cap_too_small_calls_no_model(tmp_path, fake, model, monkeypatch):
    codex, argv_dir = fake
    with pytest.raises(ValueError, match=r"^--max-total-usd 0.1: one proposer call .* no model is called"):
        rounds(tmp_path, codex, model[0], [WRITABLE], monkeypatch, cap=0.1)
    assert list(argv_dir.iterdir()) == [] and list(model[1].iterdir()) == []


def test_kn3_on_claude_code_the_probe_worst_case_counts_too(tmp_path, model, monkeypatch):
    path = tasks(tmp_path, "a", "b")
    root, found = bench.load_tasks(path)
    probe = bench.Probe(path, max_total_usd=1.0, claude="/nonexistent", logs=str(tmp_path / "logs"))
    prop = proposer.Proposer(str(model[0]), probe.logs, bench.child_env(), improve._Ledger(probe, 1.0))
    weak = "name: w\nbase: claude-code\nmodel: {adapter: anthropic, route: claude-haiku-4-5, budget: {max_usd: 0.5}}\n"
    with pytest.raises(ValueError, match=r"plus one probe \(\$1.0000\) does not fit"):  # 0.15 + 2 x 0.5 > 1.0
        improve.improve_rounds(weak, probe=probe, proposer=prop, rounds=1, k=4, tasks=found, task_root=root,
                               tasks_sha256=bench.tasks_digest(path))
    assert list(model[1].iterdir()) == []


def test_kn3_max_runs_below_one_probe_calls_no_model(tmp_path, fake, model, monkeypatch):
    with pytest.raises(ValueError, match="^--max-runs 1: fewer than one probe"):
        rounds(tmp_path, fake[0], model[0], [WRITABLE], monkeypatch, max_runs=1)
    assert list(model[1].iterdir()) == []


# --- KN4: the proposer has no tools -------------------------------------------------------------------------


def test_kn4_the_proposer_runs_with_an_empty_tool_list_and_no_agents():
    cmd = bench.argv(proposer.proposer_config(), "q")
    assert cmd[cmd.index("--tools") + 1] == "" and "--agents" not in cmd and "--allowedTools" not in cmd
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-4-5"


def test_kn4_a_proposer_run_that_offers_a_tool_is_not_used(tmp_path, fake, model, monkeypatch):
    codex, argv_dir = fake
    monkeypatch.setenv("FAKE_INIT_TOOLS", '["Read"]')
    with pytest.raises(ValueError, match="no round ran|offered tools"):
        rounds(tmp_path, codex, model[0], [WRITABLE], monkeypatch, n=1)
    assert len(list(argv_dir.iterdir())) == 2  # the input's probe; nothing the proposer said was probed


# --- rounds ----------------------------------------------------------------------------------------------------


def test_two_rounds_compose_and_the_second_sees_the_first_rounds_vectors(tmp_path, fake, model, monkeypatch):
    codex, _ = fake
    replies = [WRITABLE + "---\nprompt: {system: Be careful.}\n", "prompt: {system: Be brief.}\n"]
    result, probe, prop = rounds(tmp_path, codex, model[0], replies, monkeypatch)
    assert result["patch"] == {"prompt": {"system": "FIX-IT and run the tests."}}
    model_runs = prop.calls
    assert result["score"] == {"input": 0.0, "patched": 1.0} and model_runs == 2
    statuses = {(r["round"], r["id"]): r["status"] for r in result["proposals"]}
    assert statuses == {(1, "model-r1-1"): "composed", (1, "model-r1-2"): "rejected", (2, "model-r2-1"): "rejected"}
    second = json.loads((model[1] / "1.json").read_text())["argv"]
    ctx = json.loads(second[-1].split("Context (JSON):\n", 1)[1])
    assert [h["round"] for h in ctx["history"]] == [0, 1, 1] and ctx["history"][1]["tasks"] == {"a": True, "b": True}
    assert ctx["manifest"]["prompt"]["system"].startswith("FIX-IT")  # round 2 starts from the composed manifest
    # input 2 runs, two proposals 4 runs; round 2's input is round 1's composed manifest, already probed; +2.
    runs = probe.calls
    assert runs == 8 and result["spent_usd"] == pytest.approx(0.02)


def test_cli_propose_model_then_accept(tmp_path, fake, model, monkeypatch):
    codex, _ = fake
    (tmp_path / "weak.yaml").write_text(INPUT)
    env = {**os.environ, "RITMA_CODEX": str(codex), "RITMA_PROPOSER_CLAUDE": str(model[0]), "FAKE_REPLIES": json.dumps([WRITABLE])}
    args = [sys.executable, "-m", "ritma", "improve", str(tmp_path / "weak.yaml"), "--tasks", tasks(tmp_path, "a"),
            "--propose", "model", "--probe", "bench", "--rounds", "2", "--k", "4", "--max-runs", "10",
            "--max-total-usd", "1", "--logs", str(tmp_path / "logs"), "--library", str(tmp_path / "lib.jsonl"),
            "-o", str(tmp_path / "result.json")]
    proc = subprocess.run(args, capture_output=True, text=True, cwd=ROOT, env=env)
    assert proc.returncode == 0, proc.stderr
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["patch"]["prompt"]["system"].startswith("FIX-IT") and result["proposer"]["calls"] == 2
    accept = subprocess.run([sys.executable, "-m", "ritma", "improve-accept", str(tmp_path / "weak.yaml"),
                             str(tmp_path / "result.json"), "--library", str(tmp_path / "lib.jsonl")],
                            capture_output=True, text=True, cwd=ROOT)
    assert accept.returncode == 0, accept.stderr
    assert "FIX-IT" in (tmp_path / "weak.yaml").read_text()


def test_cli_propose_model_needs_a_cap_and_the_bench_probe(tmp_path, fake, model):
    (tmp_path / "weak.yaml").write_text(INPUT)
    base = [sys.executable, "-m", "ritma", "improve", str(tmp_path / "weak.yaml"), "--tasks", tasks(tmp_path, "a"),
            "--propose", "model", "--library", str(tmp_path / "lib.jsonl")]
    env = {**os.environ, "RITMA_CODEX": str(fake[0])}
    no_cap = subprocess.run(base + ["--probe", "bench", "--max-runs", "4"], capture_output=True, text=True, cwd=ROOT, env=env)
    assert no_cap.returncode == 1 and "--max-total-usd: required with --propose model" in no_cap.stderr
    fixture = subprocess.run(base, capture_output=True, text=True, cwd=ROOT, env=env)
    assert fixture.returncode == 1 and "--propose model: needs --probe bench" in fixture.stderr
    assert list(model[1].iterdir()) == []



def test_h1_a_model_reply_that_widens_the_sandbox_is_refused_and_never_runs(tmp_path, fake, model, monkeypatch):
    # The reviewer's repro: a model turned the input's sandbox into danger-full-access with approval never.
    codex, argv_dir = fake
    reply = "sandbox: {tier: full, network: open, approval: never}\n---\ntools: [{id: read_file}, {id: write_file}, {id: bash}, {mcp: github}]\n"
    result, _, _ = rounds(tmp_path, codex, model[0], [reply], monkeypatch, n=1)
    assert [r["status"] for r in result["proposals"]] == ["refused", "refused"] and result["patch"] is None
    modes = {json.loads(f.read_text())["argv"][json.loads(f.read_text())["argv"].index("-s") + 1] for f in argv_dir.iterdir()}
    assert modes == {"workspace-write"}
