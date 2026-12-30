"""D7: `sandbox.fs` is enforced, or nothing launches.

Unit known-negatives with the fake CLI, no model:
- K1: the claude-code build of a restricting fs has no bare Write/Edit/NotebookEdit/Read in allowed_tools, and has
  `Edit(./**)` and `Read(./**)` (the spelling the step-1 probes measured); control: a manifest with no fs keeps bare
  Write.
- K2: bench refuses a config whose not_compiled holds a restricting sandbox.fs, by name, and starts nothing; control:
  tier full / network open launches.
- K3: bash in the session with no OS layer is refused by name before launch; the same manifest without bash runs.
- K4: an fs entry that leaves the work dir (absolute, `..`, `~`, a glob) is refused at build by name; `src` and
  `./src/../src` compile; write outside read and read_only with writes are refused.
- K5: a fixture link is refused at load (check_tasks refuses any symlink in a fixture).
- B (K6): the pristine copy the check judges against is not in the workspace's parent.
- C: a task refused before launch shows `refused` with the field and the reason in the table, never FAIL.
"""
import json
import os
import sys
from pathlib import Path

import pytest

from ritma import bench
from ritma.build import build
from ritma.loader import load
from test_bench import fake, tasks  # noqa: F401  (fake is a fixture)

FS = """\
name: {name}
base: minimal
model: {{adapter: anthropic, route: claude-haiku-4-5, budget: {{max_usd: 0.5}}}}
tools: {tools}
sandbox: {sandbox}
stop_rule: {{max_steps: 5, max_seconds: 60}}
"""
RESTRICTING = "{tier: workspace_write, fs: {read: ['.'], write: ['.']}, network: open, approval: never}"
OPEN = "{tier: full, network: open, approval: never}"
FILE_TOOLS = "[{id: read_file}, {id: edit_file}, {id: write_file}]"
WITH_BASH = "[{id: read_file}, {id: edit_file}, {id: write_file}, {id: bash}]"


def manifest(name="fs", tools=FILE_TOOLS, sandbox=RESTRICTING):
    return (f"{name}.yaml", FS.format(name=name, tools=tools, sandbox=sandbox))


def built(text):
    data, errors = load(text)
    assert not errors, errors
    return build(data)


def no_os_layer(monkeypatch):
    from ritma import fs_sandbox
    monkeypatch.setattr(fs_sandbox, "os_layer", lambda: (None, "landlock ENOSYS"))


# --- K1: layer 1 compiles to Claude Code's path rules -------------------------------------------------------------

def test_k1_a_restricting_fs_compiles_to_path_rules_not_bare_tools():
    config, errors = built(manifest()[1])
    assert not errors, errors
    allowed = config["allowed_tools"]
    assert not {"Write", "Edit", "NotebookEdit", "Read"} & set(allowed)
    assert "Edit(./**)" in allowed and "Read(./**)" in allowed
    # Still listed (a consumer that enforces neither layer keeps refusing it); marked compiled for bench.
    assert "sandbox.fs" in config["not_compiled"]
    assert config["sandbox"]["fs"] == {"read": ["."], "write": ["."]}


def test_k1_control_no_fs_keeps_bare_write():
    config, errors = built(manifest(sandbox=OPEN)[1])
    assert not errors and "Write" in config["allowed_tools"]


# --- K4: scope values -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("entry", ["/abs", "../x", "a/../../x", "~", "~/x", "*.py", "src/*"])
def test_k4_an_entry_that_leaves_the_work_dir_is_refused_by_name(entry):
    sandbox = "{tier: workspace_write, fs: {read: ['.'], write: [%r]}, network: open, approval: never}" % entry
    config, errors = built(manifest(sandbox=sandbox)[1])
    assert config is None and any(e.path == "sandbox.fs.write" for e in errors)


@pytest.mark.parametrize("entry", ["src", "./src/../src"])
def test_k4_a_subpath_compiles_to_its_own_rule(entry):
    sandbox = "{tier: workspace_write, fs: {read: ['.'], write: [%r]}, network: open, approval: never}" % entry
    config, errors = built(manifest(sandbox=sandbox)[1])
    assert not errors, errors
    assert "Edit(./src/**)" in config["allowed_tools"] and "Edit(./**)" not in config["allowed_tools"]


def test_k4_write_outside_read_and_read_only_with_writes_are_refused():
    outside = "{tier: workspace_write, fs: {read: ['src'], write: ['.']}, network: open, approval: never}"
    config, errors = built(manifest(sandbox=outside)[1])
    assert config is None and any(e.path == "sandbox.fs.write" and "not readable" in e.message for e in errors)
    contradiction = "{tier: read_only, fs: {read: ['.'], write: ['.']}, network: open, approval: never}"
    config, errors = built(manifest(sandbox=contradiction)[1])
    assert config is None and any(e.path.startswith("sandbox") for e in errors)


# --- K2, K3, C: bench refuses before launch ----------------------------------------------------------------------

def test_k2_bench_refuses_an_uncompiled_restricting_fs_by_name_and_starts_nothing(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    real = bench.build

    def uncompiled(data, target="claude-code"):
        config, errors = real(data, target)
        if config is not None:
            config = dict(config, not_compiled={**config["not_compiled"], "sandbox.fs": {"read": ["."], "write": ["."]}})
            config.pop("sandbox", None)
        return config, errors

    monkeypatch.setattr(bench, "build", uncompiled)
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "refused" and "sandbox.fs" in row["reason"]
    assert result["model_calls"] == 0 and list(argv_dir.iterdir()) == []


def test_k2_control_an_unrestricted_sandbox_launches(tmp_path, fake):
    claude, argv_dir = fake
    result = bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    assert result["results"][0]["tasks"][0]["status"] == "ran" and len(list(argv_dir.iterdir())) == 1


def test_k3_bash_with_no_os_layer_is_refused_by_name_and_shows_refused(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    result = bench.bench([manifest(tools=WITH_BASH)], tasks(tmp_path, "t1"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "refused" and "sandbox.fs" in row["reason"] and "bash" in row["reason"]
    assert result["model_calls"] == 0 and list(argv_dir.iterdir()) == []
    shown = bench.table(result)
    assert "REFUSED" in shown and "FAIL" not in shown and "sandbox.fs" in shown      # C: the field and the reason


def test_k3_the_same_manifest_without_bash_is_refused_too_since_the_check_runs_the_edits(tmp_path, fake, monkeypatch):
    # Was a control ("runs on layer 1"). The task check imports the agent's edited files, and only the OS layer
    # confines it, so a restricting fs with no layer refuses with file tools
    # too. The control is now test_k2_control_an_unrestricted_sandbox_launches.
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    result = bench.bench([manifest()], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "refused" and "task check" in row["reason"] and list(argv_dir.iterdir()) == []


# --- K5: fixture links (a regression test) ----------------------------------------

def test_k5_a_fixture_link_is_refused_at_load_with_or_without_fs(tmp_path, fake):
    claude, argv_dir = fake
    path = tasks(tmp_path, "t1")
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, tmp_path / "fixtures" / "t1" / "link")
    for sandbox in (RESTRICTING, OPEN):
        with pytest.raises(ValueError, match="holds a symlink"):
            bench.bench([manifest(sandbox=sandbox)], path, claude=str(claude), logs=str(tmp_path / "logs"))
    assert list(argv_dir.iterdir()) == []


# --- B (K6): the pristine copy is out of the agent's reach -----------------------------------------------------------

def test_b_the_pristine_copy_is_not_in_the_workspaces_parent(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    parent_listing = {}
    real_start = bench._start

    def look(cmd, **popen):
        parent_listing["parent"] = sorted(os.listdir(Path(popen["cwd"]).parent))
        return real_start(cmd, **popen)

    monkeypatch.setattr(bench, "_start", look)
    result = bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    assert result["results"][0]["tasks"][0]["status"] == "ran"
    assert "pristine" not in parent_listing["parent"] and parent_listing["parent"]
    assert json.loads((argv_dir / "0.json").read_text())["cwd"]


# --- from the security review --------------------------------------

def test_a1_the_improve_probe_refuses_bash_with_no_os_layer_and_starts_nothing(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    probe = bench.Probe(str(tasks(tmp_path, "t1")), max_total_usd=1.0, claude=str(claude), logs=str(tmp_path / "l"))
    data, errors = load(manifest(tools=WITH_BASH)[1])
    assert not errors, errors
    # a refused run is not a model call and costs nothing; the probe refuses by name
    with pytest.raises(ValueError) as raised:
        probe(data, "bash")
    assert "sandbox.fs" in str(raised.value)
    assert list(argv_dir.iterdir()) == [] and len(probe.probes) == 0 and probe.spent == 0


def test_s1_improve_refuses_the_whole_run_by_name_and_spends_nothing(tmp_path, fake, monkeypatch):
    from ritma.improve import improve
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    tasks_path = tasks(tmp_path, "t1")
    probe = bench.Probe(str(tasks_path), max_total_usd=1.0, claude=str(claude), logs=str(tmp_path / "l"))
    with pytest.raises(ValueError) as raised:
        improve(manifest(tools=WITH_BASH)[1], None, [], probe=probe, tasks_sha256="t")
    assert "input" in str(raised.value) and "sandbox.fs" in str(raised.value)
    assert list(argv_dir.iterdir()) == [] and len(probe.probes) == 0 and probe.spent == 0


def test_a1_control_the_improve_probe_runs_an_unrestricted_manifest(tmp_path, fake, monkeypatch):
    # With no layer, a restricting fs now refuses with file tools too (the task check runs the
    # edits), so the control is the unrestricted manifest.
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    probe = bench.Probe(str(tasks(tmp_path, "t1")), max_total_usd=1.0, claude=str(claude), logs=str(tmp_path / "l"))
    data, errors = load(manifest(sandbox=OPEN)[1])
    assert not errors, errors
    probe(data, "files")
    assert len(list(argv_dir.iterdir())) == 1


def test_a2_an_mcp_server_with_a_restricting_fs_needs_the_os_layer(tmp_path, fake, monkeypatch):
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    tools = "[{id: read_file}, {id: write_file}, {mcp: filesystem}]"
    config, errors = built(manifest(tools=tools)[1])
    assert not errors, errors
    assert config["sandbox"]["needs_os_layer"]
    result = bench.bench([manifest(tools=tools)], tasks(tmp_path, "t1"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "refused" and "sandbox.fs" in row["reason"] and "mcp" in row["reason"]
    assert list(argv_dir.iterdir()) == []


def test_a3_no_settings_source_is_loaded_so_the_work_dir_cannot_steer_the_cli():
    # Real CLI 2.1.321 (probe record): with "" neither ~/.claude settings, .claude/settings.json nor
    # .claude/settings.local.json apply; "user", "project" and "local" each apply theirs (positive controls).
    config, errors = built(manifest()[1])
    assert not errors, errors
    cmd = bench.argv(config, "p")
    at = cmd.index("--setting-sources")
    assert cmd[at + 1] == ""


@pytest.mark.parametrize("entry", ["x),Edit,Read(", "x),Edit(~", "a,b", "a b", "a(b", "a)b", "a:b", "a;b", "a'b", 'a"b', "a\\b"])
def test_b1_a_scope_entry_outside_the_safe_characters_is_refused_by_name(entry):
    sandbox = "{tier: workspace_write, fs: {read: ['.'], write: [" + json.dumps(entry) + "]}, network: open, approval: never}"
    config, errors = built(manifest(sandbox=sandbox)[1])
    assert errors and any(e.path == "sandbox.fs.write" for e in errors)
    assert not config


def test_b1_control_the_safe_characters_compile():
    sandbox = "{tier: workspace_write, fs: {read: ['.'], write: ['src/a-b_c.d']}, network: open, approval: never}"
    config, errors = built(manifest(sandbox=sandbox)[1])
    assert not errors and "Edit(./src/a-b_c.d/**)" in config["allowed_tools"]


def test_b2_a_narrow_fs_read_needs_the_os_layer_since_path_rules_do_not_limit_reads(tmp_path, fake, monkeypatch):
    # Real CLI 2.1.321 (probe record): with only Read(./src/**) allowed, a Read of ./secret.txt still succeeds
    # (no permission_denials), so layer 1 cannot narrow reads inside the work dir.
    claude, argv_dir = fake
    no_os_layer(monkeypatch)
    narrow = "{tier: workspace_write, fs: {read: ['src'], write: ['src']}, network: open, approval: never}"
    result = bench.bench([manifest(sandbox=narrow)], tasks(tmp_path, "t1"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "refused" and "sandbox.fs" in row["reason"] and "fs.read" in row["reason"]
    assert list(argv_dir.iterdir()) == []


LOCKER = """#!{python}
import json, os
open("mod.py", "w").write("def f():\\n    return 2\\n")
open("locked.txt", "w").write("x")
os.chmod("locked.txt", 0)
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "done"}}))
"""


def test_s0_an_unreadable_workspace_file_is_named_and_never_aborts_the_bench(tmp_path):
    # a chmod-000 file the agent leaves made the final copy raise out of run_task,
    # so bench ended rc 2 and every later task was skipped. It is now skipped by name; the next task still runs.
    claude = tmp_path / "claude"
    claude.write_text(LOCKER.format(python=sys.executable))
    claude.chmod(0o755)
    result = bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1", "t2"), claude=str(claude),
                         logs=str(tmp_path / "logs"))
    rows = result["results"][0]["tasks"]
    assert [r["status"] for r in rows] == ["ran", "ran"] and all(r["passed"] for r in rows)
    assert rows[0]["workspace_unkept"] == ["locked.txt"]


def test_s0_control_a_readable_workspace_keeps_everything(tmp_path, fake):
    claude, argv_dir = fake
    result = bench.bench([manifest(sandbox=OPEN)], tasks(tmp_path, "t1"), claude=str(claude), logs=str(tmp_path / "logs"))
    row = result["results"][0]["tasks"][0]
    assert row["status"] == "ran" and "workspace_unkept" not in row

# --- the security review's further points ----------------------------------------------------------------

def test_a2_any_tool_path_rules_do_not_bind_needs_the_os_layer():
    from ritma import fs_sandbox
    scope = {"read": ["."], "write": ["."]}
    assert fs_sandbox.os_layer_causes(["Read", "Edit", "SomeNewTool"], [], scope)
    # control: file tools and the tools that touch no file need none
    assert fs_sandbox.os_layer_causes(["Read", "Write", "Edit", "Glob", "Grep", "NotebookEdit", "TaskCreate",
                                       "TaskList", "TaskUpdate", "WebFetch", "Agent"], [], scope) == []


def test_a3_layer_1_also_denies_edits_under_the_work_dirs_claude_dir():
    # Real CLI 2.1.321 (probe record): the deny holds (permission_denials=1, no file); the CLI also refuses
    # .claude/ writes on its own, so this is defence in depth; Bash is layer 2's.
    config, errors = built(manifest()[1])
    assert not errors, errors
    assert "Edit(./.claude/**)" in config["disallowed_tools"]


def test_nit_launch_refusal_recomputes_from_the_config_not_the_stored_mark(monkeypatch):
    from ritma import fs_sandbox
    no_os_layer(monkeypatch)
    config, errors = built(manifest(tools=WITH_BASH)[1])
    assert not errors, errors
    config["sandbox"]["needs_os_layer"] = []          # a tampered or stale mark
    held = fs_sandbox.launch_refusal(config)
    assert held is not None and "bash" in held
