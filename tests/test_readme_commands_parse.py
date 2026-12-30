"""Every `ritma ...` command the README quotes parses on the real command line (no command runs, no spend).

point 1: the README's recovery path said `ritma improve-library --library FILE`, which the parser
refused with `unrecognized arguments: --library` (exit 2). A command in a fenced block must parse whole; an
inline mention may be a fragment (`ritma runs --home DIR`), so it may omit a required argument, but every
option and subcommand it names must exist.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
from pathlib import Path

import pytest

from ritma.cli import parser

ROOT = Path(__file__).resolve().parent.parent
FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.M | re.S)
INLINE = re.compile(r"`((?:\.venv/bin/)?ritma [^`]+)`")
# A fragment may leave out what argparse calls required; anything else is a wrong command.
FRAGMENT_OK = re.compile(r"^(the following arguments are required|one of the arguments .* is required)")


class Refused(Exception):
    pass


def commands(text: str) -> list[tuple[str, bool]]:
    """Each (command, whole) the text quotes: whole for a fenced-block line, else an inline fragment."""
    found = []
    for block in FENCE.findall(text):
        for line in block.replace("\\\n", " ").splitlines():
            line = line.strip()
            if line.startswith(("ritma ", ".venv/bin/ritma ")):
                found.append((line, True))
    stripped = FENCE.sub("", text)
    found += [(m, False) for m in INLINE.findall(stripped)]
    return found


def parse_error(command: str) -> str | None:
    """None if the command parses; else argparse's message. Nothing is run."""
    argv = shlex.split(command, comments=True)[1:]
    original = argparse.ArgumentParser.error

    def error(self, message):
        raise Refused(message)

    argparse.ArgumentParser.error = error
    try:
        parser().parse_args(argv)
    except Refused as exc:
        return str(exc)
    except SystemExit as exc:  # --version / --help print and exit 0
        return None if exc.code in (0, None) else f"exit {exc.code}"
    finally:
        argparse.ArgumentParser.error = original
    return None


def wrong(found: list[tuple[str, bool]]) -> list[str]:
    bad = []
    for command, whole in found:
        message = parse_error(command)
        if message is None or (not whole and FRAGMENT_OK.match(message)):
            continue
        bad.append(f"{command!r}: {message}")
    return bad


def test_every_readme_ritma_command_parses():
    found = commands((ROOT / "README.md").read_text(encoding="utf-8"))
    # The scan sees both kinds, and the recovery path in particular.
    assert sum(whole for _, whole in found) >= 10
    assert any("improve-library --library" in command for command, _ in found)
    assert wrong(found) == []


@pytest.mark.parametrize("command, whole", [
    ("ritma improve-library --nosuch FILE", False),     # unknown option, even in a fragment
    ("ritma nosuch FILE", False),                       # unknown subcommand
    ("ritma runs show", True),                          # a whole command missing its argument
])
def test_a_wrong_command_is_caught(command, whole):
    # Known-negative: the check refuses what argparse refuses, so a pass above is not vacuous.
    assert wrong([(command, whole)]) != []


def test_a_fragment_may_leave_out_a_required_argument():
    assert wrong([("ritma runs --home DIR", False), ("ritma build --base deepseek-harness", False)]) == []


def test_the_scan_finds_fenced_continuations_and_inline_mentions():
    text = "x `ritma runs list --json` y\n```sh\nritma improve a.yaml --tasks t \\\n  --k 2 -o r.json  # note\n```\n"
    assert commands(text) == [("ritma improve a.yaml --tasks t    --k 2 -o r.json  # note", True),
                              ("ritma runs list --json", False)]


# --- The README's recovery path, run as written (fixture probe, model_calls 0) ------------------------------------

def _improve(library):
    return ["improve", str(ROOT / "examples/improve/harness.yaml"), "--tasks", str(ROOT / "examples/improve/tasks.json"),
            "--proposals", str(ROOT / "examples/improve/proposals"), "--allow-widen", "tools", "--library", str(library)]


def _refusal(capsys) -> dict:
    from ritma import cli
    err = capsys.readouterr().err
    run_id = re.search(r"ritma runs show (\S+) --json", err)[1]
    assert cli.main(["runs", "show", run_id, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_readme_recovery_path_runs_and_the_refusal_keeps_its_cause(tmp_path, monkeypatch, capsys):
    from ritma import cli
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    damaged = tmp_path / ".ritma" / "improve-library.jsonl"
    damaged.parent.mkdir()
    body = b'{"kind": "run"}\nnot json\n'
    damaged.write_bytes(body)
    assert cli.main(_improve(damaged)) == 1
    record = _refusal(capsys)
    assert "line 2" in json.dumps(record)            # point 2: the stored refusal names its cause
    assert damaged.read_bytes() == body
    # README: retry with --library naming a new file, then read it with `ritma improve-library --library FILE`.
    recovered = tmp_path / ".ritma" / "improve-library-recovered.jsonl"
    assert cli.main(_improve(recovered) + ["-o", str(tmp_path / "result.json")]) == 0
    capsys.readouterr()
    assert cli.main(["improve-library", "--library", str(recovered)]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows and rows == [json.loads(line) for line in recovered.read_text().splitlines()]
    # Control: the positional form reads the same rows; both forms at once is a usage error.
    assert cli.main(["improve-library", str(recovered)]) == 0
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == rows
    assert cli.main(["improve-library", str(recovered), "--library", str(damaged)]) == 2
    assert "give the library once" in capsys.readouterr().err


# --- more review points ---------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["mode-000", "directory"])
def test_an_unreadable_library_stores_its_cause_not_its_path(tmp_path, monkeypatch, capsys, kind):
    """point 1: an OSError's str() carries the --library path; the stored refusal keeps only the OS reason."""
    from ritma import cli
    if kind == "mode-000" and os.geteuid() == 0:
        pytest.skip("root reads a mode-000 file")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    private = tmp_path / "private-dir-name"
    private.mkdir()
    library = private / "private-library-name.jsonl"
    if kind == "directory":
        library.mkdir()
    else:
        library.write_text('{"kind": "run"}\n')
        library.chmod(0o000)
    try:
        assert cli.main(_improve(library)) == 1
        stored = json.dumps(_refusal(capsys))
    finally:
        if kind == "mode-000":
            library.chmod(0o600)
    assert "private-library-name" not in stored and "private-dir-name" not in stored
    cause = "Permission denied" if kind == "mode-000" else "Is a directory"
    assert cause in stored  # the cause is still named, as the printed error names it


@pytest.mark.parametrize("argv", [["improve-library", "--library="], ["improve-library", ""]])
def test_an_empty_library_is_refused_not_read_as_the_default(tmp_path, monkeypatch, capsys, argv):
    """point 2: an empty FILE is a usage error; it must not fall back to .ritma/improve-library.jsonl."""
    from ritma import cli
    monkeypatch.chdir(tmp_path)
    default = tmp_path / ".ritma" / "improve-library.jsonl"
    default.parent.mkdir()
    default.write_text('{"kind": "run", "marker": "DEFAULT-ROW"}\n')
    assert cli.main(argv) == 2
    out = capsys.readouterr()
    assert "DEFAULT-ROW" not in out.out and "empty" in out.err


def test_known_negative_the_default_library_is_still_read_without_a_file(tmp_path, monkeypatch, capsys):
    """known negative for point 2: with no FILE at all, improve-library reads the default library (so the refusal above is not vacuous)."""
    from ritma import cli
    monkeypatch.chdir(tmp_path)
    default = tmp_path / ".ritma" / "improve-library.jsonl"
    default.parent.mkdir()
    default.write_text('{"kind": "run", "marker": "DEFAULT-ROW"}\n')
    assert cli.main(["improve-library"]) == 0
    assert "DEFAULT-ROW" in capsys.readouterr().out


@pytest.mark.parametrize("body", [
    b'{"kind": "run"}\nSECRET-MARKER-7f3a not json at all\n',                       # unparsable line
    b'{"kind": "run"}\n["SECRET-MARKER-7f3a"]\n',                                    # not an object
    b'{"kind": "proposal", "note": "SECRET-MARKER-7f3a"}\n',                         # proposal without its digest
    b'{"kind": "run", "result_sha256": ["SECRET-MARKER-7f3a"]}\n',                   # digest not text
])
def test_a_content_damaged_library_keeps_its_content_out_of_the_stored_refusal(tmp_path, monkeypatch, capsys, body):
    """review point 4: the stored cause names the line and the rule, never the library's text (a planted marker)."""
    from ritma import cli
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    library = tmp_path / ".ritma" / "improve-library.jsonl"
    library.parent.mkdir()
    library.write_bytes(body)
    assert cli.main(_improve(library)) == 1
    stored = json.dumps(_refusal(capsys))
    assert "SECRET-MARKER-7f3a" not in stored
    assert "line " in stored  # the cause is still named
