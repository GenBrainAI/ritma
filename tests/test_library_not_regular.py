"""Review points on a library that is not a regular file.

point 1: a --library that is a link (symbolic or hard) or a special file was refused on stderr only (runs=0), while a
folder's refusal reaches the run store; _refuse then still tried append_library and printed a second, misleading
"cannot write the library". The refusal must reach the run store, once, and the library must not be written.
point 2: `ritma improve-library FIFO` (the reader) blocked forever; it must refuse a non-regular file at once.
point 3: no CLI test showed that a hard-linked library makes no model call (only check_library was called directly).
point 4: open_private's os.fdopen runs outside the close-on-error block, so an argument io.open rejects before it owns
the fd leaked it, after the file had already been truncated; the arguments are checked before the file is opened.
"""
import json
import os
import re
import subprocess
import sys

import pytest

from ritma import private
from test_bench import fake  # noqa: F401 (fixture)
from test_improve_bench import cli
from test_readme_commands_parse import ROOT, _improve

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")


def _library(tmp_path, kind):
    """A --library of the given kind, and the file a write through it would reach (None when there is none)."""
    library, victim = tmp_path / "lib.jsonl", tmp_path / "victim.jsonl"
    if kind == "fifo":
        os.mkfifo(library)
        return library, None
    victim.write_text("")
    if kind == "symlink":
        library.symlink_to(victim)
    elif kind == "dangling":
        victim.unlink()
        library.symlink_to(victim)
    elif kind == "hardlink":
        os.link(victim, library)
    return library, victim


def _stored(capsys):
    """The run-store record the refusal points to, and the printed errors; a refusal printed only is a failure."""
    from ritma import cli as ritma_cli
    err = capsys.readouterr().err
    found = re.search(r"ritma runs show (\S+) --json", err)
    assert found, f"the refusal reached no store: {err!r}"
    assert ritma_cli.main(["runs", "show", found[1], "--json"]) == 0
    return json.loads(capsys.readouterr().out), err


def _argv(command, tmp_path, library):
    if command == "improve":
        return _improve(library)
    result = tmp_path / "result.json"
    result.write_text("{}")
    return ["improve-accept", str(ROOT / "examples/improve/harness.yaml"), str(result), "--library", str(library)]


@needs_fifo
@pytest.mark.parametrize("command", ["improve", "improve-accept"])
@pytest.mark.parametrize("kind", ["symlink", "dangling", "hardlink", "fifo"])
def test_a_linked_or_special_library_refusal_is_stored_once(tmp_path, monkeypatch, capsys, command, kind):
    from ritma import cli as ritma_cli
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    library, victim = _library(tmp_path, kind)
    assert ritma_cli.main(_argv(command, tmp_path, library)) == 1
    stored, err = _stored(capsys)
    assert "cannot write the library" not in err       # no second, misleading error after the refusal
    # The new route's own reason, not read_library's "must be a regular file".
    assert stored["refusal"]["field"] == "improve.library", stored
    assert "is not a regular file (a link" in json.dumps(stored), stored
    if victim is not None and kind != "dangling":
        assert victim.read_text() == ""                  # nothing written through the link
    if kind == "dangling":
        assert not victim.exists()


@pytest.mark.parametrize("command", ["improve", "improve-accept"])
def test_control_a_folder_library_refusal_is_still_stored(tmp_path, monkeypatch, capsys, command):
    from ritma import cli as ritma_cli
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    library = tmp_path / "lib.jsonl"
    library.mkdir()
    assert ritma_cli.main(_argv(command, tmp_path, library)) == 1
    assert "Is a directory" in json.dumps(_stored(capsys)[0])


def _improve_library(path):
    return subprocess.run([sys.executable, "-m", "ritma", "improve-library", str(path)], capture_output=True,
                          text=True, cwd=ROOT, env=os.environ, timeout=30)


@needs_fifo
@pytest.mark.parametrize("kind", ["fifo", "link-to-a-fifo"])
def test_improve_library_refuses_a_fifo_at_once(tmp_path, kind):
    fifo = tmp_path / "lib.fifo"
    os.mkfifo(fifo)
    path = fifo
    if kind == "link-to-a-fifo":
        path = tmp_path / "lib.jsonl"
        path.symlink_to(fifo)
    try:
        proc = _improve_library(path)
    except subprocess.TimeoutExpired:
        raise AssertionError("improve-library blocked on a FIFO") from None
    assert proc.returncode == 1 and "regular file" in proc.stderr, proc.stderr
    assert proc.stdout == ""


def test_control_improve_library_still_prints_a_regular_library(tmp_path):
    library = tmp_path / "lib.jsonl"
    library.write_text('{"kind": "run", "marker": "ROW-1"}\n')
    proc = _improve_library(library)
    assert proc.returncode == 0, proc.stderr
    assert [json.loads(line)["marker"] for line in proc.stdout.splitlines()] == ["ROW-1"]


def test_a_hardlinked_library_makes_no_model_call(tmp_path, fake):
    claude, argv_dir = fake
    victim = tmp_path / "victim.jsonl"
    victim.write_text("")
    os.link(victim, tmp_path / "lib.jsonl")
    proc = cli(tmp_path, claude, "--max-total-usd", "3")
    assert proc.returncode == 1, proc.stderr
    assert list(argv_dir.iterdir()) == []              # no probe, no proposer: nothing was paid for
    assert "regular file" in proc.stderr
    assert victim.read_text() == ""


def _open_fds():
    fds = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
    return sorted(os.listdir(fds)) if os.path.isdir(fds) else None


@pytest.mark.parametrize("mode, encoding", [("wb", "utf-8"), ("r", None), ("w+", "utf-8")])
def test_a_bad_mode_is_refused_before_the_file_is_opened(tmp_path, mode, encoding):
    record = tmp_path / "record.txt"
    record.write_text("KEEP\n")
    before = _open_fds()
    with pytest.raises(ValueError):
        stream = private.open_private(record, mode, encoding=encoding)
        stream.close()
    assert record.read_text() == "KEEP\n"                # not truncated
    if before is not None:
        assert _open_fds() == before                     # no fd leaked


def test_control_the_fixed_modes_still_write(tmp_path):
    private.write_private(tmp_path / "record.txt", "x\n")
    with private.open_private(tmp_path / "record.txt", "a", append=True, encoding="utf-8") as stream:
        stream.write("y\n")
    with private.open_private(tmp_path / "stream.jsonl") as stream:   # the default "wb" (bench, proposer)
        stream.write(b"z\n")
    assert (tmp_path / "record.txt").read_text() == "x\ny\n" and (tmp_path / "stream.jsonl").read_bytes() == b"z\n"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user")
@pytest.mark.parametrize("command", ["improve", "improve-accept"])
@pytest.mark.parametrize("kind", ["folder-0600", "name-too-long", "parent-is-a-file"])
def test_a_library_that_cannot_be_looked_at_stores_its_refusal(tmp_path, monkeypatch, capsys, command, kind):
    """An lstat error on --library (EACCES, ENAMETOOLONG, ENOTDIR) is a stored refusal, never a traceback."""
    from ritma import cli as ritma_cli
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    locked = tmp_path / "locked"
    if kind == "folder-0600":
        locked.mkdir()
        library = locked / "lib.jsonl"
        library.write_text("")
        locked.chmod(0o600)                              # no search bit: lstat of the library is EACCES
    elif kind == "name-too-long":
        library = tmp_path / ("x" * 300)
    else:
        (tmp_path / "plain").write_text("KEEP\n")
        library = tmp_path / "plain" / "lib.jsonl"
    try:
        assert ritma_cli.main(_argv(command, tmp_path, library)) == 1
    finally:
        if locked.exists():
            locked.chmod(0o700)
    stored, err = _stored(capsys)
    assert stored["refusal"]["field"] == "improve.library" and "is unreadable (" in json.dumps(stored), stored
    assert str(library) not in json.dumps(stored)       # the OS reason only, never the path
    if kind == "parent-is-a-file":
        assert (tmp_path / "plain").read_text() == "KEEP\n"


@pytest.mark.parametrize("encoding", ["rot13", "base64", "no-such-codec"])
def test_a_non_text_encoding_is_refused_before_the_file_is_opened(tmp_path, encoding):
    """codecs.lookup accepts rot13 and base64; io.open does not, so the check must be io's own."""
    record = tmp_path / "record.txt"
    record.write_text("KEEP\n")
    before = _open_fds()
    with pytest.raises(LookupError):
        stream = private.open_private(record, "w", encoding=encoding)
        stream.close()
    assert record.read_text() == "KEEP\n"                # not truncated
    if before is not None:
        assert _open_fds() == before                     # no fd leaked
