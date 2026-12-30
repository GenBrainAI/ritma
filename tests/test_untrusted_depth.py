"""CI check: every CLI entry point that parses untrusted input refuses deep nesting cleanly.

Deep nesting in
untrusted JSON or YAML reached RecursionError or ran for minutes. Each entry point listed here must
exit 1 within the timeout, print no traceback, and say why. A new command that parses a file
belongs in ENTRY_POINTS.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEPTH = 20000
RUN = "20260101T000000Z-00000000"


@pytest.fixture
def files(tmp_path):
    deep_yaml = tmp_path / "deep.yaml"
    deep_yaml.write_text("name: probe\nbase: minimal\nprompt: {system: " + "[" * DEPTH + "]" * DEPTH + "}\n")
    deep_json = tmp_path / "deep.json"
    deep_json.write_text("[" * DEPTH + "]" * DEPTH)
    good = tmp_path / "good.yaml"
    good.write_text("name: probe\nbase: minimal\n")
    home = tmp_path / "home"  # a run store whose one record is deep JSON
    (home / "runs" / RUN).mkdir(parents=True)
    (home / "runs" / RUN / "record.json").write_text("[" * DEPTH + "]" * DEPTH)
    for name, argv, log in (("run_argv", "[" * DEPTH + "]" * DEPTH, ""),
                            ("run_log", '["claude", "-p", "q", "--system-prompt", "s"]', "[" * DEPTH + "]" * DEPTH)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "argv.json").write_text(argv)
        (tmp_path / name / "stream.jsonl").write_text(log + "\n")
    return {"run_argv": tmp_path / "run_argv", "run_log": tmp_path / "run_log", "yaml": deep_yaml, "json": deep_json, "good": good, "home": home,
            "library": tmp_path / "library.jsonl"}


ENTRY_POINTS = {
    "validate": lambda f: ["validate", f["yaml"]],
    "resolve": lambda f: ["resolve", f["yaml"]],
    "build": lambda f: ["build", f["yaml"]],
    "fixture-record": lambda f: ["fixture-record", f["yaml"], "--input", "q"],
    "fixture-replay": lambda f: ["fixture-replay", f["json"]],
    "fixture-evaluate manifest": lambda f: ["fixture-evaluate", f["yaml"], f["good"], f["json"]],
    "fixture-evaluate tasks": lambda f: ["fixture-evaluate", f["good"], f["good"], f["json"]],
    "runs show": lambda f: ["runs", "--home", f["home"], "show", RUN, "--json"],
    "runs list": lambda f: ["runs", "--home", f["home"], "list", "--json"],
    "improve manifest": lambda f: ["improve", f["yaml"], "--tasks", f["json"],
                                    "--propose", "tools", "--library", f["library"]],
    "improve tasks": lambda f: ["improve", f["good"], "--tasks", f["json"],
                                 "--propose", "tools", "--library", f["library"]],
    "improve library": lambda f: ["improve", f["good"], "--tasks", f["json"],
                                   "--propose", "tools", "--library", f["json"]],
    "improve bench tasks": lambda f: ["improve", f["good"], "--tasks", f["yaml"], "--probe", "bench",
                                       "--max-total-usd", "1", "--propose", "tools", "--library", f["library"],
                                       "--claude", "/nonexistent/claude"],
    "improve-accept": lambda f: ["improve-accept", f["good"], f["json"],
                                  "--library", f["library"]],
    "improve-library": lambda f: ["improve-library", f["json"]],
    "bench manifest": lambda f: ["bench", f["yaml"], "--tasks", f["yaml"], "--claude", "/nonexistent/claude"],
    "bench-replay argv": lambda f: ["bench-replay", f["run_argv"]],
    "bench-replay log": lambda f: ["bench-replay", f["run_log"]],
    "bench tasks": lambda f: ["bench", f["good"], "--tasks", f["yaml"], "--claude", "/nonexistent/claude"],
}


# Commands whose file arguments are never parsed, each with why. Everything else must be in ENTRY_POINTS.
EXEMPT = {"verify-source": "the archive is hashed as bytes, never parsed"}


def test_every_cli_command_is_checked_or_exempt():
    """N2: the list comes from the parser, so a new file command cannot escape this check."""
    from ritma.cli import parser
    sub = next(a for a in parser()._actions if a.dest == "command")
    commands = set(sub.choices)
    covered = {name.split()[0] for name in ENTRY_POINTS} | set(EXEMPT)
    assert commands == covered, f"classify: {sorted(commands - covered)}; stale: {sorted(covered - commands)}"


@pytest.mark.parametrize("name", sorted(ENTRY_POINTS))
def test_deep_input_is_refused_cleanly(files, name):
    result = subprocess.run([sys.executable, "-m", "ritma", *map(str, ENTRY_POINTS[name](files))], cwd=ROOT,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 1, (result.returncode, result.stderr[-300:])
    assert "Traceback" not in result.stderr
    assert result.stderr.strip() or '"error"' in result.stdout  # runs --json reports errors as data
