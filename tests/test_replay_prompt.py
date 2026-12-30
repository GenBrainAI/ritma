"""The opening message bench-replay rebuilds is the prompt the run was given, whatever stands before the CLI.

With a compiled sandbox.fs bench puts the OS layer's command, which has a `--` of its own, before claude's. Every
command here is composed by the code that runs it (`ritma.fs_sandbox`, `bench.argv`, `ritma.runtimes`), never typed
in by hand; no model is called. bench never puts the layer around codex or cursor: their commands are here as they
are, so that nothing said here is about wrapped ones.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import test_bench_codex as codex_runs
import test_bench_cursor as cursor_runs
import test_replay as logs
import test_replay_codex as codex_logs
import test_replay_cursor as cursor_logs
from ritma import bench, fs_sandbox, replay
from ritma.runtimes import codex_argv, cursor_argv
from test_bench import fake  # noqa: F401  (fixture)
from test_d7_fs_sandbox import OPEN, RESTRICTING, built, manifest
from test_d7_layer2 import SCOPE, seatbelt_standin

ROOT = Path(__file__).resolve().parent.parent
PROMPTS = ["Fix it.", "--", "-p", "--tools Read", "a -- b", "-- x"]
FD = 9


def opening(run: Path) -> str:
    return replay.rebuild(run)["steps"][0]["input"]["messages"][0]["content"]


def claude_run(tmp_path, prompt, layer=None, launch_fd=None):
    """A run dir with claude's real command for `prompt`, inside `layer` when one is named."""
    config, errors = built(manifest(sandbox=RESTRICTING if layer else OPEN)[1])
    assert not errors, errors
    cmd = bench.argv(config, prompt, sys.executable)
    if layer:
        for name in ("ws/src", "tmp", "home", "state"):
            (tmp_path / name).mkdir(parents=True)
        cmd, _ = fs_sandbox.wrap(cmd, layer, ws=tmp_path / "ws", tmp=tmp_path / "tmp", scope=SCOPE,
                                 home=tmp_path / "home", state=tmp_path / "state", launch_fd=launch_fd)
    run = logs.write_run(tmp_path / "run", logs.CONVERSATION)
    lines = (run / "stream.jsonl").read_text().splitlines()
    lines[0] = json.dumps({"type": "system", "subtype": "init", "tools": config["tools"]})
    (run / "stream.jsonl").write_text("\n".join(lines) + "\n")
    (run / "argv.json").write_text(json.dumps(cmd))
    return run


# --- claude: the layer's own `--` is not the prompt's ---------------------------------------------------------------

@pytest.mark.parametrize("prompt", PROMPTS)
@pytest.mark.parametrize("layer,launch_fd", [("landlock", FD), ("landlock", None), ("seatbelt", FD), ("seatbelt", None)])
def test_inside_the_os_layer_the_opening_is_the_prompt(tmp_path, prompt, layer, launch_fd):
    assert opening(claude_run(tmp_path, prompt, layer, launch_fd)) == prompt


@pytest.mark.parametrize("prompt", PROMPTS)
def test_without_a_layer_the_opening_is_the_prompt(tmp_path, prompt):
    assert opening(claude_run(tmp_path, prompt)) == prompt


def test_an_older_run_has_its_prompt_after_p(tmp_path):
    assert opening(logs.write_run(tmp_path / "run", logs.CONVERSATION)) == "Fix it."


# --- codex and cursor, as bench runs them: no layer around them ------------------------------------------------------

def codex_run(tmp_path, prompt):
    argv = codex_argv(codex_runs.config_of(codex_runs.manifest()[1]), prompt, "codex")
    return codex_logs.write_run(tmp_path / "run", argv=argv)


def cursor_run(tmp_path, prompt):
    run = cursor_logs.write_run(tmp_path / "run")
    argv = cursor_argv(cursor_runs.config_of(cursor_runs.manifest()[1]), prompt, "cursor-agent")
    (run / "argv.json").write_text(json.dumps(argv))
    return run


@pytest.mark.parametrize("prompt", PROMPTS)
@pytest.mark.parametrize("make", [codex_run, cursor_run])
def test_the_opening_of_codex_and_cursor_is_the_prompt(tmp_path, make, prompt):
    assert opening(make(tmp_path, prompt)) == prompt


@pytest.mark.parametrize("change", [lambda argv: argv[:-2] + argv[-1:], lambda argv: argv[:-1], lambda argv: argv[:-2]],
                         ids=["no dashes", "no prompt", "neither"])
@pytest.mark.parametrize("make", [codex_run, cursor_run])
def test_known_negative_codex_and_cursor_without_a_prompt_after_dashes_refuse(tmp_path, make, change):
    run = make(tmp_path, "Fix it.")
    path = run / "argv.json"
    path.write_text(json.dumps(change(json.loads(path.read_text()))))
    with pytest.raises(replay.ReplayError, match="^argv.json: no prompt after --"):
        replay.rebuild(run)


# --- through bench and the command line -------------------------------------------------------------------------------

def one_task(tmp_path, prompt):
    fixture = tmp_path / "fixtures" / "t1"
    fixture.mkdir(parents=True)
    (fixture / "mod.py").write_text("def f():\n    return 1\n")
    (fixture / "test_mod.py").write_text("import mod\n\n\ndef test_f():\n    assert mod.f() == 2\n")
    path = tmp_path / "tasks.yaml"
    path.write_text("tasks:\n" + f"  - {{id: t1, fixture: fixtures/t1, prompt: {json.dumps(prompt)}, "
                    "check: [python, -m, pytest, -q, -p, no:cacheprovider], protect: [test_mod.py], "
                    "editable: [mod.py], expect_tests: ['test_mod::test_f']}\n")
    return str(path)


def benched(tmp_path, claude, prompt, sandbox=RESTRICTING):
    """(the task's row, its run dir) of one bench run with the stand-in claude."""
    result = bench.bench([manifest(sandbox=sandbox)], one_task(tmp_path, prompt), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "ran", row
    return row, Path(row["log"]).parent


@pytest.mark.parametrize("prompt", ["Make f return 2.", "--", "- make f return 2"])
def test_bench_replay_shows_the_tasks_prompt_of_a_run_with_a_scope(tmp_path, fake, monkeypatch, prompt):  # noqa: F811
    seatbelt_standin(tmp_path, monkeypatch)
    row, run = benched(tmp_path, fake[0], prompt)
    shown = subprocess.run([sys.executable, "-m", "ritma", "bench-replay", str(run), "--inputs"],
                           capture_output=True, text=True, cwd=ROOT)
    assert shown.returncode == 0, shown.stderr
    body = json.loads(shown.stdout)
    assert body["matched"] and body["recorded"] and "replay_error" not in row
    assert body["inputs"]["step 1"]["messages"] == [{"role": "user", "content": prompt}]


def test_known_negative_an_opening_that_is_not_the_tasks_prompt_is_an_error_not_a_match(tmp_path, fake, monkeypatch):  # noqa: F811
    # replay.json is made by the same rebuild that replay compares it with, so a wrong opening would match itself.
    # Only bench knows the prompt that was ordered: here the kept argv holds another one.
    keep = bench.write_private

    def other(path, text):
        if Path(path).name == "argv.json":
            text = json.dumps(json.loads(text)[:-1] + ["Something else."])
        return keep(path, text)
    monkeypatch.setattr(bench, "write_private", other)
    row, run = benched(tmp_path, fake[0], "Make f return 2.", sandbox=OPEN)
    assert not (run / "replay.json").exists()
    assert row["replay_error"].startswith("step 1: ") and "Something else." not in row["replay_error"]


def test_a_run_that_ended_before_its_first_step_is_recorded_as_before(tmp_path):
    # Nothing was rebuilt, so there is no opening to compare, and no error to report.
    claude = tmp_path / "claude"
    claude.write_text(f"#!{sys.executable}\nimport json, sys\nargv = sys.argv\n"
                      "tools = argv[argv.index('--tools') + 1].split(',')\n"
                      "print(json.dumps({'type': 'system', 'subtype': 'init', 'tools': tools}))\n")
    claude.chmod(0o755)
    row, run = benched(tmp_path, claude, "Make f return 2.", sandbox=OPEN)
    assert "replay_error" not in row and json.loads((run / "replay.json").read_text())["steps"] == []
