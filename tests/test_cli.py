"""Tests for the `ritma validate` command line: output and exit codes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted((ROOT / "examples").glob("*.yaml"))


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "ritma", *args], capture_output=True, text=True, cwd=ROOT)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_valid_example_exits_0_and_prints_ok(path):
    import yaml

    result = run_cli("validate", str(path))
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"OK {yaml.safe_load(path.read_text())['name']}\n"
    assert result.stderr == ""


def test_unvetted_tool_exits_1_naming_field(tmp_path):
    path = tmp_path / "h.yaml"
    path.write_text("name: x\nbase: minimal\ntools:\n  - {id: grep}\n  - {id: glob}\n  - {id: curl_pipe_sh}\n")
    result = run_cli("validate", str(path))
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.startswith("tools[2].id: not in the vetted registry")


def test_code_exits_1_one_line_per_error(tmp_path):
    sentinel = tmp_path / "sentinel"
    path = tmp_path / "h.yaml"
    path.write_text(
        "name: x\nbase: minimal\n"
        f"prompt:\n  system: !!python/object/apply:os.system ['touch {sentinel}']\n"
        "hooks: !!js 'require(\"fs\")'\n"
    )
    result = run_cli("validate", str(path))
    assert result.returncode == 1
    lines = result.stderr.splitlines()
    assert [line.split(": ", 1)[0] for line in lines] == ["prompt.system", "hooks"]
    assert not sentinel.exists()


def test_inline_hook_script_exits_1(tmp_path):
    path = tmp_path / "h.yaml"
    path.write_text("name: x\nbase: minimal\nhooks:\n  - {on: pre_tool, tool: bash, run: ./guard.sh}\n")
    result = run_cli("validate", str(path))
    assert result.returncode == 1
    assert result.stderr.startswith("hooks[0].run: code is not allowed")


def test_invalid_yaml_exits_1(tmp_path):
    path = tmp_path / "h.yaml"
    path.write_text("name: [x\n")
    result = run_cli("validate", str(path))
    assert result.returncode == 1
    assert "invalid YAML" in result.stderr


def test_missing_file_exits_2(tmp_path):
    result = run_cli("validate", str(tmp_path / "absent.yaml"))
    assert result.returncode == 2
    assert "cannot read" in result.stderr


def test_version_exits_0_and_prints_the_pyproject_version():
    import tomllib

    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    result = run_cli("--version")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"ritma {version}\n"
    assert result.stderr == ""
    # Control: without --version a command is still required.
    assert run_cli().returncode == 2


def test_version_without_package_metadata_says_so(monkeypatch, capsys):
    from importlib import metadata

    from ritma import cli

    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == "ritma unknown (package metadata not found; install ritma with pip)\n"
