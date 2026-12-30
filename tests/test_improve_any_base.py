"""Improve on any base: `ritma improve` probes and composes on the deepseek-harness target too.

Model-free and data-only: the probe reads what the build target would show the model (for deepseek, the
persona prompt and the enabled tool plugins of profile_patch). A proposal the target cannot express is
refused by name, through the target's own refusal.
"""
import json

import pytest

from ritma.cli import main
from ritma.fixtures import record
from ritma.improve import improve, read_library

DS = """name: probe
base: deepseek-harness
prompt: {system: Answer.}
tools: [{id: read_file}]
"""
TASKS = [{"id": "keep-read", "input": "q", "expected": "fs.read"},
         {"id": "gain-word", "input": "q", "expected": "alpha"},
         {"id": "gain-search", "input": "q", "expected": "tool-fs-search"}]
WORD = "prompt: {system: Answer with alpha.}\n"
SEARCH = "tools: [{id: read_file}, {id: grep}, {id: glob}]\n"


def status(result):
    return {p["id"]: p["status"] for p in result["proposals"]}


def test_deepseek_fixture_shows_persona_and_enabled_tools():
    from ritma.loader import load
    data, _ = load(DS)
    trace = record(data, "q", "echo-visible", target="deepseek-harness")
    assert trace["output"] == "Answer.\nfs.read" and trace["target"] == "deepseek-harness" and trace["model_calls"] == 0


def test_improve_composes_on_the_deepseek_target():
    result = improve(DS, TASKS, [("search.yaml", SEARCH), ("word.yaml", WORD)], mode="echo-visible", judge="contains",
                     allow_widen=("tools",))
    assert result["target"] == "deepseek-harness" and result["model_calls"] == 0
    assert status(result) == {"search.yaml": "composed", "word.yaml": "composed"}
    assert result["score"] == {"input": 1 / 3, "patched": 1.0}


@pytest.mark.parametrize("patch,named", [("tools: [{id: web_fetch}]\n", "web_fetch"),
                                         ("tools: [{id: read_file}, {id: grep}]\n", "grep and glob"),
                                         ("sandbox: {tier: full, network: open, approval: never}\n", "sandbox.tier")])
def test_a_proposal_the_target_cannot_express_is_refused_by_name(patch, named):
    result = improve(DS, TASKS, [("bad.yaml", patch), ("word.yaml", WORD)], mode="echo-visible", judge="contains",
                     allow_widen=("tools",))
    bad = next(p for p in result["proposals"] if p["id"] == "bad.yaml")
    assert bad["status"] == "refused" and named in bad["reason"]
    assert status(result)["word.yaml"] == "composed"


def test_propose_tools_on_deepseek_refuses_what_it_cannot_express(tmp_path):
    m, t, lib, out = tmp_path / "m.yaml", tmp_path / "t.json", tmp_path / "l.jsonl", tmp_path / "r.json"
    m.write_text(DS)
    t.write_text(json.dumps(TASKS))
    assert main(["improve", str(m), "--tasks", str(t), "--propose", "tools", "--allow-widen", "tools", "--k", "20", "--library", str(lib),
                 "-o", str(out)]) == 0
    s = status(json.loads(out.read_text()))
    assert s["gen-add-tool-web_fetch"] == "refused" and s["gen-add-tool-list_dir"] == "refused"
    assert s["gen-add-tool-grep"] == "refused"  # grep alone: the upstream plugin is grep+glob together
    assert s["gen-add-tool-bash"] == "rejected"  # expressible, gains nothing


def test_explicit_wrong_base_is_refused_and_logged(tmp_path):
    m, t, lib = tmp_path / "m.yaml", tmp_path / "t.json", tmp_path / "l.jsonl"
    m.write_text(DS)
    t.write_text(json.dumps(TASKS))
    (tmp_path / "p").mkdir()
    assert main(["improve", str(m), "--tasks", str(t), "--proposals", str(tmp_path / "p"), "--base", "claude-code",
                 "--library", str(lib)]) == 1
    assert [r["kind"] for r in read_library(lib)] == ["run-refused"]


def test_known_negative_claude_code_traces_are_unchanged():
    from ritma.loader import load
    data, _ = load("name: probe\nbase: minimal\n")
    assert "target" not in record(data, "q", "echo-user")  # old traces still replay byte-for-byte
