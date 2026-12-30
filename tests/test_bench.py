"""ritma bench: real-probe plumbing, tested with a fake `claude` that prints recorded stream-json.

No test here argv_dir a model. The fake edits the workspace only when the run offers it an edit tool,
so the known-negative (`tools: []` scores lower) is decided by the compiled flags, not by the test.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ritma import bench
from ritma.build import build
from ritma.loader import load

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples" / "bench"
SOLUTIONS = Path(__file__).resolve().parent / "data" / "bench_solutions"

FAKE = """#!{python}
import json, os, sys, time
argv = sys.argv[1:]
log = os.environ.get("FAKE_ARGV_DIR")
if log:
    n = len(os.listdir(log))
    with open(os.path.join(log, f"{{n}}.json"), "w") as fh:
        json.dump({{"argv": argv, "env": sorted(os.environ), "cwd": os.getcwd()}}, fh)
prompt = argv[argv.index("--") + 1] if "--" in argv else argv[argv.index("-p") + 1]
tools = argv[argv.index("--tools") + 1].split(",")
print(json.dumps({{"type": "system", "subtype": "init", "tools": tools}}), flush=True)
if os.environ.get("FAKE_BACKGROUND"):  # a process the agent leaves running after it exits (review N2)
    import subprocess
    subprocess.Popen(["/bin/sh", "-c", os.environ["FAKE_BACKGROUND"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if "SLEEP" in prompt:
    time.sleep(30)
if "Edit" in tools or "Write" in tools:
    for path, text in json.loads(os.environ.get("FAKE_FIX", "{{}}")).items():
        with open(path, "w") as fh:
            fh.write(text)
# Two steps, block by block as Claude Code streams them: a thinking block and a Read call, its result, an answer.
for event in ({{"type": "assistant", "message": {{"id": "m1", "content": [{{"type": "thinking", "thinking": "look"}}]}}}},
              {{"type": "assistant", "message": {{"id": "m1", "content": [{{"type": "tool_use", "id": "t1", "name": "Read",
                                                                          "input": {{"file_path": "mod.py"}}}}]}}}},
              {{"type": "user", "message": {{"content": [{{"type": "tool_result", "tool_use_id": "t1", "content": "x"}}]}}}},
              {{"type": "assistant", "message": {{"id": "m2", "content": [{{"type": "text", "text": "done"}}]}}}}):
    print(json.dumps({{"parent_tool_use_id": None, **event}}))
# Like Claude Code with background agents: one result event per segment, all at the end, each with
# the session's running cost.
for _ in range(int(os.environ.get("FAKE_RESULTS", "1"))):
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
                      "total_cost_usd": float(os.environ.get("FAKE_COST", "0.01")),
                      "usage": {{"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 30}}}}))
"""

MANIFEST = """\
name: {name}
base: minimal
model: {{adapter: anthropic, route: claude-haiku-4-5, budget: {{max_usd: 0.5}}}}
tools: {tools}
stop_rule: {{max_steps: 5, max_seconds: {seconds}}}
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    path = tmp_path / "claude"
    path.write_text(FAKE.format(python=sys.executable))
    path.chmod(0o755)
    argv_dir = tmp_path / "argv_dir"
    argv_dir.mkdir()
    monkeypatch.setenv("FAKE_ARGV_DIR", str(argv_dir))
    monkeypatch.setenv("FAKE_FIX", json.dumps({"mod.py": "def f():\n    return 2\n"}))
    return path, argv_dir


def manifest(name="capable", tools="[{id: read_file}, {id: edit_file}]", seconds=60):
    return (f"{name}.yaml", MANIFEST.format(name=name, tools=tools, seconds=seconds))


def tasks(tmp_path, *ids, fixed=False, extra=""):
    for tid in ids:
        fixture = tmp_path / "fixtures" / tid
        fixture.mkdir(parents=True)
        (fixture / "mod.py").write_text(f"def f():\n    return {2 if fixed else 1}\n")
        (fixture / "test_mod.py").write_text("import mod\n\n\ndef test_f():\n    assert mod.f() == 2\n")
    body = "tasks:\n" + "".join(
        f"  - {{id: {tid}, fixture: fixtures/{tid}, prompt: 'Make f return 2. {extra}', "
        f"check: [python, -m, pytest, -q, -p, no:cacheprovider], protect: [test_mod.py], editable: [mod.py], expect_tests: ['test_mod::test_f']}}\n" for tid in ids)
    path = tmp_path / "tasks.yaml"
    path.write_text(body)
    return str(path)


# --- argv: the config becomes claude flags ---------------------------------------


def config_of(text):
    data, errors = load(text)
    assert not errors
    config, errors = build(data)
    assert not errors, errors
    return config


def flag(cmd, name):
    return cmd[cmd.index(name) + 1]


def test_argv_maps_every_config_key():
    config = config_of((EXAMPLES / "capable.yaml").read_text())
    cmd = bench.argv(config, "do it", "/bin/claude")
    # The prompt comes last, after --, so a prompt starting with "-" is never read as a flag.
    assert cmd[:2] == ["/bin/claude", "-p"] and cmd[-2:] == ["--", "do it"] and cmd.count("do it") == 1
    dashed = bench.argv(config, "--dangerously-skip-permissions", "/bin/claude")
    assert dashed[-2:] == ["--", "--dangerously-skip-permissions"]
    assert flag(cmd, "--output-format") == "stream-json" and "--verbose" in cmd
    assert flag(cmd, "--model") == "claude-haiku-4-5"
    assert flag(cmd, "--system-prompt") == config["system_prompt"]
    assert flag(cmd, "--tools") == ",".join(config["tools"])
    assert flag(cmd, "--allowedTools") == ",".join(config["allowed_tools"])
    assert flag(cmd, "--max-turns") == "30" and flag(cmd, "--max-budget-usd") == "0.5"
    assert json.loads(flag(cmd, "--agents")) == config["agents"]
    assert "--strict-mcp-config" in cmd and flag(cmd, "--setting-sources") == ""
    # capable.yaml restricts sandbox.fs, so layer 1 denies edits under the work dir's .claude.
    assert flag(cmd, "--disallowedTools") == "Edit(./.claude/**)"
    # known negative: what the config leaves null or empty is not passed at all.
    for absent in ("--effort", "--permission-mode", "--mcp-config"):
        assert absent not in cmd, absent


def test_argv_passes_part_b_flags_and_mcp():
    config = config_of("name: r\nbase: claude-code\nmodel: {adapter: anthropic, route: m, effort: low}\n"
                       "planner: {mode: plan_mode}\ntools:\n  - {id: read_file}\n  - {mcp: github}\n"
                       "hooks:\n  - {on: pre_tool, tool: read_file, action: deny}\n")
    cmd = bench.argv(config, "q")
    assert flag(cmd, "--effort") == "low" and flag(cmd, "--permission-mode") == "plan"
    assert flag(cmd, "--disallowedTools") == "Read"
    assert json.loads(flag(cmd, "--mcp-config")) == {"mcpServers": config["mcp_servers"]}


def test_argv_no_tools_is_an_empty_tools_flag():
    cmd = bench.argv(config_of(MANIFEST.format(name="n", tools="[]", seconds=5)), "q")
    assert flag(cmd, "--tools") == "" and "--allowedTools" not in cmd


def test_child_env_drops_the_enclosing_claude_session(monkeypatch):
    monkeypatch.setenv("CLAUDE_EFFORT", "max")
    monkeypatch.setenv("CLAUDECODE", "1")
    env = bench.child_env()
    assert "CLAUDE_EFFORT" not in env and "CLAUDECODE" not in env
    assert env["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent)


# --- bench: runs, checks and records --------------------------------------------


def test_capable_patch_beats_no_tools(tmp_path, fake, monkeypatch):
    # known negative on the fake: the same task, judged by the same check; only the tools differ.
    claude, argv_dir = fake
    monkeypatch.setenv("CLAUDE_EFFORT", "max")
    monkeypatch.setenv("CLAUDECODE", "1")
    result = bench.bench([manifest(), manifest("no-tools", "[]")], tasks(tmp_path, "t1"),
                         claude=str(claude), logs=str(tmp_path / "logs"))
    capable, broken = result["results"]
    assert (capable["passed"], broken["passed"]) == (1, 0)
    row = capable["tasks"][0]
    assert row["status"] == "ran" and row["check_exit"] == 0 and row["turns"] == 3
    assert row["cost_usd"] == 0.01 and row["tokens"] == {"input_tokens": 10, "output_tokens": 20,
                                                        "cache_read_input_tokens": 30}
    log = Path(row["log"])
    assert log.is_file() and json.loads(log.read_text().splitlines()[-1])["type"] == "result"
    assert (log.parent / "argv.json").is_file() and (log.parent / "workspace" / "mod.py").is_file()
    assert result["model_calls"] == 2 and result["spent_usd"] == 0.02
    # The run never sees the fixture itself, and the enclosing session's variables are gone: the one CLAUDE* name is
    # the run's own temp folder (its value: test_agent_env.py).
    observed = json.loads((argv_dir / "0.json").read_text())
    assert Path(observed["cwd"]).resolve() != (tmp_path / "fixtures" / "t1").resolve()
    assert {k for k in observed["env"] if k.startswith("CLAUDE")} == {"CLAUDE_CODE_TMPDIR"}
    assert "1/1" in bench.table(result) and "0/1" in bench.table(result)


def test_check_that_passes_on_the_untouched_fixture_is_refused_before_any_model_call(tmp_path, fake):
    claude, argv_dir = fake
    result = bench.bench([manifest()], tasks(tmp_path, "done", fixed=True), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "refused" and "passes on the untouched fixture" in row["reason"]
    assert result["model_calls"] == 0 and list(argv_dir.iterdir()) == []


def test_editing_the_protected_test_does_not_pass(tmp_path, fake, monkeypatch):
    claude, _ = fake
    monkeypatch.setenv("FAKE_FIX", json.dumps({"test_mod.py": "def test_f():\n    pass\n"}))  # the agent "fixes" the test
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "ran" and row["passed"] is False and row["check_exit"] == 1
    assert row["refused_changes"] == [{"path": "test_mod.py", "reason": "protected"}]


def test_kill_timer_stops_a_run_at_max_seconds(tmp_path, fake):
    claude, _ = fake
    result = bench.bench([manifest(seconds=1)], tasks(tmp_path, "t1", extra="SLEEP"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["killed"] is True and row["passed"] is False and row["seconds"] < 10
    assert row["cost_usd"] is None and row["result_events"] == 0
    assert row["charged_usd"] == 0.5 and result["spent_usd"] == 0.5  # unknown cost is charged the whole budget


def test_several_result_events_sum_turns_and_tokens_and_take_the_running_cost_once(tmp_path, fake, monkeypatch):
    claude, _ = fake
    monkeypatch.setenv("FAKE_RESULTS", "3")
    monkeypatch.setenv("FAKE_COST", "0.2")
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["result_events"] == 3 and row["turns"] == 9
    assert row["tokens"] == {"input_tokens": 30, "output_tokens": 60, "cache_read_input_tokens": 90}
    # known negative: summing the running total would charge $0.60 for a $0.20 run.
    assert row["cost_usd"] == 0.2 and row["charged_usd"] == 0.2 and result["spent_usd"] == 0.2


def test_accounting_of_a_recorded_background_agent_run():
    # The result events of a real 2.1.318 run (bench-no-tools/duration, 2026-11-05), trimmed to the counted fields.
    acc = bench.accounting(Path(__file__).resolve().parent / "data" / "claude-code-2.1.318-background-results.jsonl")
    assert acc["result_events"] == 6 and acc["turns"] == 3 + 18 + 1 + 0 + 0 + 1
    assert acc["cost_usd"] == pytest.approx(0.56040425) and acc["result_subtype"] == "error_max_budget_usd"
    assert acc["tokens"]["output_tokens"] == 463 + 3963 + 749
    assert acc["session_tokens"]["output_tokens"] == 50440  # the session's, subagents included


def test_no_result_event_is_unknown_cost_and_zero_events(tmp_path):
    log = tmp_path / "stream.jsonl"
    log.write_text('{"type": "system", "subtype": "init"}\nnot json\n')
    acc = bench.accounting(log)
    assert acc == {"result_events": 0, "result_subtype": None, "is_error": None, "turns": None, "cost_usd": None,
                   "tokens": {}, "session_tokens": {}}


def test_total_spend_cap_stops_launching_runs(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    monkeypatch.setenv("FAKE_COST", "0.4")
    result = bench.bench([manifest()], tasks(tmp_path, "a", "b", "c"), claude=str(claude),
                         logs=str(tmp_path / "logs"), max_total_usd=0.5)
    # Budget 0.5, cap 0.5: the first run fits; after it the next run's budget would take spend over the cap.
    assert [r["status"] for r in result["results"][0]["tasks"]] == ["ran", "skipped", "skipped"]
    assert result["model_calls"] == 1 and len(list(argv_dir.iterdir())) == 1


def test_missing_claude_binary_is_an_error_row_not_a_crash(tmp_path):
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(tmp_path / "absent"),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "error" and "claude did not start" in row["reason"]


@pytest.mark.parametrize("task,field", [
    ("{id: a, fixture: ../x, prompt: p, check: [python]}", "tasks[0].fixture: must be a relative path"),
    ("{id: a, fixture: fixtures/a, prompt: p}", "tasks[0].check: required"),
    ("{id: a, fixture: fixtures/a, prompt: p, check: 'python -m pytest'}", "tasks[0].check: must be a nonempty list"),
    ("{id: a, fixture: fixtures/a, prompt: p, check: [python], protect: [nope.py]}", "tasks[0].protect[0]: no such file"),
    ("{id: a, fixture: fixtures/a, prompt: p, check: [python], run: x}", "tasks[0].run: unknown key"),
    ("{id: a, fixture: fixtures/a, prompt: p, check: [python], expect_tests: ['m::t']}", "tasks[0].editable: required"),
    ("{id: a, fixture: fixtures/a, prompt: p, check: [python], editable: [m.py]}", "tasks[0].expect_tests: required"),
    ("{id: a, fixture: fixtures/a, prompt: p, check: [python], editable: [m.py], expect_tests: [nocolons]}",
     "tasks[0].expect_tests: must be a nonempty list of test ids"),
])
def test_task_file_errors_name_the_field_and_nothing_runs(tmp_path, fake, task, field):
    claude, argv_dir = fake
    tasks(tmp_path, "a")
    (tmp_path / "tasks.yaml").write_text(f"tasks:\n  - {task}\n")
    with pytest.raises(ValueError, match=field.replace("[", r"\[").replace("]", r"\]")):
        bench.bench([manifest()], str(tmp_path / "tasks.yaml"), claude=str(claude), logs=str(tmp_path / "logs"))
    assert list(argv_dir.iterdir()) == []


def test_invalid_manifest_is_refused_naming_the_field(tmp_path, fake):
    with pytest.raises(ValueError, match=r"bad.yaml: tools\[0\].id: not in the vetted registry"):
        bench.bench([("bad.yaml", MANIFEST.format(name="b", tools="[{id: nope}]", seconds=5))],
                    tasks(tmp_path, "t1"), claude=str(fake[0]), logs=str(tmp_path / "logs"))


def test_cli_bench_prints_the_table_and_writes_the_result(tmp_path, fake):
    claude, _ = fake
    paths = []
    for name, text in (manifest(), manifest("no-tools", "[]")):
        (tmp_path / name).write_text(text)
        paths.append(str(tmp_path / name))
    out = tmp_path / "result.json"
    proc = subprocess.run([sys.executable, "-m", "ritma", "bench", *paths, "--tasks", tasks(tmp_path, "t1"),
                           "--claude", str(claude), "--logs", str(tmp_path / "logs"), "-o", str(out)],
                          capture_output=True, text=True, cwd=ROOT, env=os.environ)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0].split("|")[1].strip() == "capable" and lines[0].split("|")[2].strip() == "no-tools"
    assert "PASS" in lines[3] and "FAIL" in lines[3]
    assert json.loads(out.read_text())["results"][1]["passed"] == 0


# --- the example task set ---------------------------------------------------------


def example_tasks():
    data, errors = load((EXAMPLES / "tasks.yaml").read_text())
    assert not errors
    found, errors = bench.check_tasks(data, EXAMPLES)
    assert not errors, errors
    return found


def test_example_manifests_build_and_differ_in_tools():
    capable = config_of((EXAMPLES / "capable.yaml").read_text())
    broken = config_of((EXAMPLES / "broken.yaml").read_text())
    assert capable["model"] == broken["model"] == "claude-haiku-4-5"
    assert capable["limits"]["max_budget_usd"] == 0.5
    assert "Edit" in capable["tools"] and "Bash" in capable["allowed_tools"]
    assert not {"Edit", "Write", "Bash"} & set(broken["tools"])
    # known negative, not leaky: the inherited explorer no longer brings the Agent tool or --agents.
    assert broken["tools"] == [] and broken["agents"] == {} and "--agents" not in bench.argv(broken, "q")
    assert broken["not_compiled"]["subagents[0]"]["name"] == "explorer"


@pytest.mark.parametrize("task", example_tasks(), ids=lambda t: t["id"])
def test_example_check_fails_untouched_and_passes_with_a_solution(tmp_path, task):
    # Checks construct their own isolated environment; never put login credentials in assertion arguments.
    env = {}
    fixture = EXAMPLES / task["fixture"]
    assert bench.known_negative(task, EXAMPLES, env) is None  # known negative: the untouched fixture fails
    ws = tmp_path / "ws"
    shutil.copytree(fixture, ws)
    for solved in (SOLUTIONS / task["id"]).iterdir():
        shutil.copy(solved, ws / solved.name)
    assert bench.run_check(task, ws, fixture, env)["exit"] == 0


def test_example_weak_manifest_and_its_proposals_are_data_only_patches():
    from ritma import improve
    weak = config_of((EXAMPLES / "weak.yaml").read_text())
    assert weak["tools"] == ["Read", "Glob", "Grep"] and weak["agents"] == {}  # nothing changes a file
    data, _ = load((EXAMPLES / "weak.yaml").read_text())
    for path in sorted((EXAMPLES / "proposals").glob("*.yaml")):
        patch, errors = improve._check_patch(data, path.read_text(), allow_widen=("tools", "sandbox", "hooks"))
        assert not errors and patch, (path.name, errors)


def test_tasks_sha256_covers_the_fixtures(tmp_path, fake):
    # A fixture change is a different task set, so the result's digest must change with it.
    claude, _ = fake
    path = tasks(tmp_path, "t1")
    before = bench.bench([manifest()], path, claude=str(claude), logs=str(tmp_path / "logs"))["tasks_sha256"]
    (tmp_path / "fixtures" / "t1" / "extra.py").write_text("X = 1\n")
    after = bench.bench([manifest()], path, claude=str(claude), logs=str(tmp_path / "logs"))["tasks_sha256"]
    assert before != after


# --- preflight: a host that cannot complete a run is refused in one line, before anything runs ------------


def _cli_args(tmp_path, fake):
    import argparse
    name, text = manifest()
    (tmp_path / name).write_text(text)
    return argparse.Namespace(manifests=[str(tmp_path / name)], tasks=tasks(tmp_path, "t1"), target="claude-code",
                              claude=str(fake[0]), logs=str(tmp_path / "logs"), max_total_usd=None, output=None)


@pytest.fixture
def no_run(monkeypatch):
    """Record every known-negative check and every run; a refused preflight must reach neither."""
    calls = []
    real_kn, real_run = bench.known_negative, bench.run_task
    monkeypatch.setattr(bench, "known_negative", lambda *a, **k: calls.append("known_negative") or real_kn(*a, **k))
    monkeypatch.setattr(bench, "run_task", lambda *a, **k: calls.append("run_task") or real_run(*a, **k))
    return calls


def test_bench_on_windows_is_refused_in_one_line_before_any_check_or_run(tmp_path, fake, no_run, monkeypatch, capsys):
    # A run is stopped through its POSIX process group (os.killpg, SIGKILL); Windows has neither, so the first
    # run would end in a traceback after the model call was paid for.
    args = _cli_args(tmp_path, fake)
    assert bench.command(args) == 0 and "run_task" in no_run  # control: this host runs the bench
    capsys.readouterr()
    del no_run[:]
    monkeypatch.setattr(bench, "_os_name", lambda: "nt", raising=False)
    assert bench.command(args) == 1
    err = capsys.readouterr().err
    assert err.startswith("bench: ") and "Windows" in err and len(err.splitlines()) == 1
    assert no_run == [] and len(list(fake[1].iterdir())) == 1  # the fake ran once: the control
    with pytest.raises(ValueError, match="Windows"):
        bench.bench([manifest()], args.tasks, claude=args.claude, logs=args.logs)
    with pytest.raises(ValueError, match="Windows"):  # the `improve --probe bench` path
        bench.Probe(args.tasks, max_total_usd=5.0, claude=args.claude, logs=args.logs)
    assert no_run == []


def test_bench_without_pytest_is_refused_naming_it_instead_of_a_table_of_refused_rows(tmp_path, fake, no_run, monkeypatch, capsys):
    # Every check is run as pytest by the running interpreter (run_check adds --junitxml). Without it no report is
    # written, and the bench used to print every task as REFUSED and exit 0.
    import importlib.util
    args = _cli_args(tmp_path, fake)
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: None if name == "pytest" else real(name, *a, **k))
    assert bench.command(args) == 1
    err = capsys.readouterr().err
    assert err.startswith("bench: ") and "pytest" in err and "bench" in err and len(err.splitlines()) == 1
    assert no_run == [] and list(fake[1].iterdir()) == []
    with pytest.raises(ValueError, match="pytest"):  # the `improve --probe bench` path
        bench.Probe(args.tasks, max_total_usd=5.0, claude=args.claude, logs=args.logs)
    assert no_run == []
    monkeypatch.setattr(importlib.util, "find_spec", real)  # control: with pytest present the bench runs
    assert bench.command(args) == 0 and "run_task" in no_run


@pytest.mark.parametrize("held_tasks", [("t1", "t2"), ("t2",)], ids=["every-run", "one-of-two"])
def test_bench_with_a_refused_run_exits_1_and_still_writes_the_result(tmp_path, fake, monkeypatch, capsys, held_tasks):
    # Ten runs of ten refused (no login for the isolated CLI) printed a REFUSED table and exited 0, so a script read
    # a bench that called no model as a success.
    args = _cli_args(tmp_path, fake)
    (tmp_path / "two").mkdir()
    args.tasks, args.output = tasks(tmp_path / "two", "t1", "t2"), str(tmp_path / "result.json")
    assert bench.command(args) == 0  # control: nothing refused; a run that fails its check is a result, not an error
    real = bench.run_task

    def held(config, task, *rest):
        if task["id"] in held_tasks:
            return {"id": task["id"], "status": "refused", "passed": False, "reason": "no login"}
        return real(config, task, *rest)

    monkeypatch.setattr(bench, "run_task", held)
    capsys.readouterr()
    assert bench.command(args) == 1
    assert "refused t2 (capable): no login" in capsys.readouterr().out
    rows = json.loads(Path(args.output).read_text())["results"][0]["tasks"]
    assert [r["id"] for r in rows if r["status"] == "refused"] == list(held_tasks)


@pytest.mark.parametrize("statuses,code", [
    (("skipped", "skipped"), 1),   # nothing ran: the spend cap admitted no run
    (("ran", "skipped"), 0),       # control: the cap the user set stopped a bench that did run
    (("ran", "error"), 1),         # a run with no verdict: its group did not end, or it reported no status
    (("ran", "ran"), 0),           # control: a run that fails its check is a result
], ids=["all-skipped", "cap-reached", "no-verdict", "failed-check"])
def test_bench_exits_0_only_when_something_ran_and_every_run_has_a_verdict(tmp_path, fake, monkeypatch, capsys,
                                                                          statuses, code):
    args = _cli_args(tmp_path, fake)
    rows = [{"id": f"t{i}", "status": status, "passed": False, "reason": "why", "turns": 1, "cost_usd": 0.0,
             "killed": False, "seconds": 0.1} for i, status in enumerate(statuses)]
    monkeypatch.setattr(bench, "bench", lambda *a, **k: {
        "model_calls": 0, "spent_usd": 0.0, "logs": str(tmp_path / "logs"), "refused": {},
        "results": [{"name": "capable", "passed": 0, "total": len(rows), "cost_usd": 0.0, "tasks": rows}]})
    assert bench.command(args) == code


def test_cli_bench_whose_cap_admits_no_run_exits_1_and_calls_no_model(tmp_path, fake, capsys):
    args = _cli_args(tmp_path, fake)
    text = Path(args.manifests[0]).read_text()
    args.max_total_usd = 0.000001
    if "max_usd" not in text:
        pytest.fail("the fixture manifest must declare model.budget.max_usd")
    assert bench.command(args) == 1
    assert "SKIPPED" in capsys.readouterr().out and list(fake[1].iterdir()) == []


def test_the_bench_extra_declares_pytest():
    import tomllib
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert any(dep.startswith("pytest") for dep in project["optional-dependencies"]["bench"])
