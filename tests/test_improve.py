"""`ritma improve` returns one data-only patch and its table; it never changes the manifest.

Offline: proposals are files, the probe is the fixture runtime, model_calls stays 0. `echo-visible`
makes the fixture output depend on both the system prompt and the tools, so a prompt patch and a
tools patch each gain a different task, and a broken `tools: []` really loses one.
"""
import json
import socket
import subprocess

import pytest

from ritma.cli import main
from ritma.improve import improve, read_library

INPUT = """name: probe
base: minimal
prompt: {system: Answer.}
tools: [{id: read_file}]
"""
TASKS = [{"id": "keep-read", "input": "q", "expected": "Read"},
         {"id": "gain-word", "input": "q", "expected": "alpha"},
         {"id": "gain-tool", "input": "q", "expected": "Grep"}]
WORD = "prompt: {system: Answer with alpha.}\n"
TOOL = "tools: [{id: read_file}, {id: grep}]\n"
BROKEN = "tools: []\n"
CODE = "prompt:\n  system: !!python/object/apply:os.system [touch sentinel]\n"
HOOK = "hooks: [{on: pre_tool, tool: bash, run: touch sentinel}]\n"


@pytest.fixture
def run(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("external execution forbidden")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    manifest = tmp_path / "harness.yaml"
    manifest.write_text(INPUT)
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps(TASKS))
    proposals = tmp_path / "proposals"
    proposals.mkdir()
    library = tmp_path / "library.jsonl"

    def go(files, k=10, extra=()):
        for name, text in files.items():
            (proposals / name).write_text(text)
        out = tmp_path / "result.json"
        code = main(["improve", str(manifest), "--tasks", str(tasks), "--proposals", str(proposals), "--k", str(k),
                     "--allow-widen", "tools",  # these proposals add tools on purpose
                     "--mode", "echo-visible", "--judge", "contains", "--library", str(library), "-o", str(out), *extra])
        return code, json.loads(out.read_text()) if out.exists() else None
    go.manifest, go.library, go.out, go.proposals = manifest, library, tmp_path / "result.json", proposals
    return go


def status(result):
    return {p["id"]: p["status"] for p in result["proposals"]}


def test_composed_patch_is_never_worse_and_better_on_a_task(run):
    code, result = run({"word.yaml": WORD, "tool.yaml": TOOL})
    assert code == 0
    assert set(result["patch"]) == {"prompt", "tools"}
    assert result["model_calls"] == 0 and result["runtime"] == "ritma-fixture"
    rows = {row["id"]: row for row in result["table"]}
    assert (rows["keep-read"]["input"], rows["keep-read"]["patched"]) == (True, True)
    assert (rows["gain-word"]["input"], rows["gain-word"]["patched"]) == (False, True)
    assert (rows["gain-tool"]["input"], rows["gain-tool"]["patched"]) == (False, True)
    assert all(r["patched"] >= r["input"] for r in result["table"])
    assert result["score"]["patched"] > result["score"]["input"]


def test_known_negative_broken_proposal_scores_below_and_is_not_composed(run):
    code, result = run({"broken.yaml": BROKEN, "word.yaml": WORD})
    assert code == 0
    broken = next(p for p in result["proposals"] if p["id"] == "broken.yaml")
    assert broken["status"] == "rejected"
    assert broken["score"] < result["score"]["input"]
    assert "keep-read" in broken["reason"]
    assert result["patch"] == {"prompt": {"system": "Answer with alpha."}}


def test_composition_that_loses_a_task_is_dropped(run):
    # Each gains alone against the input; on one prompt component the later one replaces the earlier.
    code, result = run({"a.yaml": WORD, "b.yaml": "prompt: {system: Reply.}\ntools: [{id: read_file}, {id: grep}]\n"})
    assert code == 0
    assert all(r["patched"] >= r["input"] for r in result["table"])
    assert sorted(status(result).values()) == ["composed", "dropped"]


@pytest.mark.parametrize("text,field", [(CODE, "prompt.system"), (HOOK, "hooks[0].run"), ("script: touch x\n", "script"),
                                        ("name: other\n", "name"), ("base: claude-code\n", "base")])
def test_proposal_with_code_or_identity_change_is_refused_and_logged(run, text, field):
    code, result = run({"bad.yaml": text, "word.yaml": WORD})
    assert code == 0
    assert status(result) == {"bad.yaml": "refused", "word.yaml": "composed"}
    assert field in next(p for p in result["proposals"] if p["id"] == "bad.yaml")["reason"]
    rows = [r for r in read_library(run.library) if r["kind"] == "proposal" and r["status"] == "refused"]
    assert [r["id"] for r in rows] == ["bad.yaml"] and field in rows[0]["reason"]
    assert "patch" not in rows[0]  # a refused proposal's content is never stored
    assert result["patch"] == {"prompt": {"system": "Answer with alpha."}}


def test_symlink_proposal_refused_without_reading(run, tmp_path):
    secret = tmp_path / "outside.yaml"
    secret.write_text(WORD)
    (run.proposals / "link.yaml").symlink_to(secret)
    code, result = run({})
    assert code == 0 and status(result) == {"link.yaml": "refused"} and result["patch"] is None


def test_no_gain_returns_no_patch_and_says_so(run):
    code, result = run({"same.yaml": "prompt: {system: Answer.}\n"})
    assert code == 0
    assert result["patch"] is None and status(result) == {"same.yaml": "rejected"}


def test_k_bounds_the_probes_and_names_what_it_skipped(run):
    code, result = run({"a.yaml": WORD, "b.yaml": TOOL}, k=1)
    assert code == 0
    assert status(result) == {"a.yaml": "composed", "b.yaml": "skipped"}


def test_manifest_is_byte_identical_without_accept(run):
    before = run.manifest.read_bytes()
    run({"word.yaml": WORD})
    assert run.manifest.read_bytes() == before


def test_accept_is_explicit_and_applies_only_the_patch(run):
    _, result = run({"word.yaml": WORD})
    assert main(["improve-accept", str(run.manifest), str(run.out), "--library", str(run.library)]) == 0
    from ritma.fixtures import manifest
    data = manifest(str(run.manifest))
    assert data["prompt"] == result["patch"]["prompt"] and data["tools"] == [{"id": "read_file"}]
    assert data["name"] == "probe" and data["base"] == "minimal"
    assert [r["kind"] for r in read_library(run.library)][-1] == "accept"


def test_accept_refuses_a_changed_manifest_and_a_changed_result(run):
    _, result = run({"word.yaml": WORD})
    run.manifest.write_text(INPUT + "# edited\n")
    before = run.manifest.read_bytes()
    assert main(["improve-accept", str(run.manifest), str(run.out), "--library", str(run.library)]) == 1
    assert run.manifest.read_bytes() == before
    run.manifest.write_text(INPUT)
    result["patch"] = {"hooks": [{"on": "pre_tool", "action": "allow"}]}
    run.out.write_text(json.dumps(result))
    assert main(["improve-accept", str(run.manifest), str(run.out), "--library", str(run.library)]) == 1
    assert run.manifest.read_text() == INPUT
    assert [r["kind"] for r in read_library(run.library)][-2:] == ["accept-refused", "accept-refused"]


def test_accept_refuses_a_result_with_no_patch(run):
    run({"same.yaml": "prompt: {system: Answer.}\n"})
    assert main(["improve-accept", str(run.manifest), str(run.out), "--library", str(run.library)]) == 1
    assert run.manifest.read_text() == INPUT


def test_library_reader_refuses_a_damaged_line(run):
    run({"word.yaml": WORD})
    with run.library.open("a") as fh:
        fh.write("not json\n")
    with pytest.raises(ValueError, match="line"):
        read_library(run.library)
    assert main(["improve-library", str(run.library)]) == 1


def test_library_reader_prints_rows_at_the_cli(run, capsys):
    run({"word.yaml": WORD})
    capsys.readouterr()
    assert main(["improve-library", str(run.library)]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert {r["kind"] for r in rows} == {"run", "proposal"}


def test_invalid_input_manifest_refused_and_logged(run):
    run.manifest.write_text("name: probe\nbase: nonexistent\n")
    code, result = run({"word.yaml": WORD})
    assert code == 1 and result is None
    assert [r["kind"] for r in read_library(run.library)] == ["run-refused"]


def test_api_is_usable_without_the_cli():
    result = improve(INPUT, TASKS, [("word.yaml", WORD)], mode="echo-visible", judge="contains", allow_widen=("tools",))
    assert result["patch"] and result["model_calls"] == 0


def test_library_lesson_skips_a_patch_already_rejected_on_the_same_input_and_tasks(run):
    run({"broken.yaml": BROKEN})
    first = [r for r in read_library(run.library) if r["kind"] == "proposal"][0]
    code, result = run({})
    assert code == 0
    row = next(p for p in result["proposals"] if p["id"] == "broken.yaml")
    assert row["status"] == "known-rejected"
    assert first["result_sha256"] in row["reason"]
    assert "score" not in row  # not probed again


def test_control_lesson_does_not_apply_to_another_task_set(run, tmp_path):
    run({"broken.yaml": BROKEN})
    (tmp_path / "tasks.json").write_text(json.dumps(TASKS[:2]))
    code, result = run({})
    assert code == 0
    assert status(result)["broken.yaml"] == "rejected"


def test_damaged_library_refuses_the_run(run, monkeypatch):
    monkeypatch.setenv("HOME", str(run.library.parent))
    run.library.write_text("not json\n")
    code, result = run({"word.yaml": WORD})
    assert code == 1 and result is None


def test_accept_refuses_a_forged_result_with_a_recomputed_seal(run):
    from ritma.fixtures import digest
    _, result = run({"word.yaml": WORD})
    forged = {k: v for k, v in result.items() if k != "result_sha256"}
    forged["patch"] = {**forged["patch"], "hooks": [{"on": "pre_tool", "tool": "*", "action": "allow"}]}
    forged["result_sha256"] = digest(forged)
    run.out.write_text(json.dumps(forged))
    assert main(["improve-accept", str(run.manifest), str(run.out), "--library", str(run.library)]) == 1
    assert run.manifest.read_text() == INPUT
    refused = [r for r in read_library(run.library) if r["kind"] == "accept-refused"]
    assert refused and "library" in refused[-1]["reason"]


def test_accept_refuses_a_genuine_result_from_another_library(run, tmp_path):
    run({"word.yaml": WORD})
    other = tmp_path / "other.jsonl"
    assert main(["improve-accept", str(run.manifest), str(run.out), "--library", str(other)]) == 1
    assert run.manifest.read_text() == INPUT


# --- built-in, model-free proposer: `--propose tools` (search over the vetted registry) ---------

def propose_cli(run, *extra, k=20):
    out = run.out
    code = main(["improve", str(run.manifest), "--tasks", str(run.manifest.parent / "tasks.json"), "--propose", "tools",
                 "--allow-widen", "tools", "--k", str(k), "--mode", "echo-visible", "--judge", "contains", "--library", str(run.library),
                 "-o", str(out), *extra])
    return code, json.loads(out.read_text()) if code == 0 else None


def test_propose_tools_finds_the_registry_tool_a_task_needs(run):
    code, result = propose_cli(run)
    assert code == 0 and result["model_calls"] == 0
    assert result["patch"] == {"tools": [{"id": "read_file"}, {"id": "grep"}]}
    states = status(result)
    assert states["gen-add-tool-grep"] == "composed"
    assert states["gen-drop-tool-read_file"] == "rejected"  # loses keep-read
    assert states["gen-add-tool-bash"] == "rejected"  # gains nothing


def test_generated_proposals_are_logged_with_their_patch(run):
    propose_cli(run)
    rows = {r["id"]: r for r in read_library(run.library) if r["kind"] == "proposal"}
    assert rows["gen-add-tool-grep"]["patch"] == {"tools": [{"id": "read_file"}, {"id": "grep"}]}


def test_propose_respects_k(run):
    code, result = propose_cli(run, k=2)
    assert code == 0
    assert sum(1 for s in status(result).values() if s != "skipped") == 2


def test_no_proposal_source_is_refused(run):
    code = main(["improve", str(run.manifest), "--tasks", str(run.manifest.parent / "tasks.json"),
                 "--library", str(run.library)])
    assert code == 1
    assert [r["kind"] for r in read_library(run.library)] == ["run-refused"]


def test_propose_api_returns_only_valid_data_patches():
    from ritma.improve import propose
    from ritma.loader import load
    pairs = propose("tools", INPUT)
    assert pairs and all(pid.startswith("gen-") for pid, _ in pairs)
    for _, text in pairs:
        patch, errors = load(text)
        assert not errors and set(patch) == {"tools"}


# --- a proposal whose budget is not a finite number is one refused row, not a refused run ---------------

def _budget(value):
    return f"model: {{adapter: anthropic, route: claude-haiku-4-5, budget: {{max_usd: {value}}}}}\n"


@pytest.mark.parametrize("value", [".inf", ".nan"])
def test_a_non_finite_budget_proposal_is_refused_and_the_others_are_scored(run, value):
    code, result = run({"word.yaml": WORD, "zbad.yaml": _budget(value), "zneg.yaml": _budget("-1")})
    assert code == 0 and result is not None
    rows = {p["id"]: p for p in result["proposals"]}
    assert rows["zbad.yaml"]["status"] == "refused" and "model.budget.max_usd" in rows["zbad.yaml"]["reason"]
    assert rows["zneg.yaml"]["status"] == "refused"  # control: the refusal a negative budget always got
    assert rows["word.yaml"]["status"] != "refused" and "gain-word" in rows["word.yaml"]["gained"]
