"""Review points on the files ritma writes for its own records.

point 1: a --library that is a link (or another non-regular file) was refused only when the result was appended,
after improve had paid for its probes; it must be refused before the first model call.
point 2: when os.fdopen fails after it has taken the fd, open_private closed the fd a second time, so EBADF masked
the real error (and in a threaded process could close an fd another thread had just been given).
point 3: on Windows the fd must be opened O_BINARY, or a text write gets its newline translated twice.
A hardlinked record file or library is written through; without O_NOFOLLOW (Windows)
append_library follows a link.
"""
import errno
import os

import pytest

from ritma import improve, private
from test_bench import fake  # noqa: F401 (fixture)
from test_improve_bench import cli


@pytest.mark.parametrize("kind", ["link-to-a-file", "dangling-link"])
def test_a_linked_library_is_refused_before_any_model_call(tmp_path, fake, kind):
    claude, argv_dir = fake
    target = tmp_path / "victim.jsonl"
    if kind == "link-to-a-file":
        target.write_text("")
    (tmp_path / "lib.jsonl").symlink_to(target)
    proc = cli(tmp_path, claude, "--max-total-usd", "3")
    assert proc.returncode == 1, proc.stderr
    assert list(argv_dir.iterdir()) == []              # no probe, no proposer: nothing was paid for
    assert "regular file" in proc.stderr
    if kind == "link-to-a-file":
        assert target.read_text() == ""
    else:
        assert not target.exists()


def test_control_a_regular_library_still_runs_and_records(tmp_path, fake):
    claude, argv_dir = fake
    (tmp_path / "lib.jsonl").write_text("")
    proc = cli(tmp_path, claude, "--max-total-usd", "3")
    assert proc.returncode == 0, proc.stderr
    assert list(argv_dir.iterdir()) and (tmp_path / "lib.jsonl").read_text()


def test_an_fdopen_failure_raises_its_own_error_not_ebadf(tmp_path):
    # io.open has already closed the fd when its text layer fails; a second close would raise EBADF instead.
    with pytest.raises(LookupError):
        private.open_private(tmp_path / "record.txt", "w", encoding="no-such-codec")


def test_the_record_fd_is_opened_binary_where_the_platform_has_o_binary(tmp_path, monkeypatch):
    marker = 1 << 30                                   # stands in for Windows' O_BINARY; no Linux flag uses it
    opened_flags = []
    real_open = os.open

    def recording_open(path, flags, mode=0o777, **kw):
        opened_flags.append(flags)
        return real_open(path, flags & ~marker, mode, **kw)

    monkeypatch.setattr(os, "O_BINARY", marker, raising=False)
    monkeypatch.setattr(os, "open", recording_open)
    private.write_private(tmp_path / "record.txt", "a\nb\n")
    assert opened_flags and opened_flags[-1] & marker
    assert (tmp_path / "record.txt").read_bytes() == b"a\nb\n"


def test_a_hardlinked_record_file_is_refused_and_its_twin_unchanged(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("KEEP\n")
    os.link(victim, tmp_path / "record.txt")
    try:
        private.write_private(tmp_path / "record.txt", "x\n")
    except OSError as exc:
        assert exc.errno == errno.EMLINK, exc
    else:
        raise AssertionError("a hardlinked record file was written")
    assert victim.read_text() == "KEEP\n"


def test_a_hardlinked_library_is_refused_before_any_paid_step(tmp_path):
    victim = tmp_path / "victim.jsonl"
    victim.write_text("")
    os.link(victim, tmp_path / "lib.jsonl")
    try:
        improve.check_library(tmp_path / "lib.jsonl")
    except ValueError as exc:
        assert "regular file" in str(exc)
    else:
        raise AssertionError("a hardlinked library passed the preflight")


def test_without_o_nofollow_a_linked_record_path_is_still_refused(tmp_path, monkeypatch):
    victim = tmp_path / "victim.txt"
    victim.write_text("KEEP\n")
    (tmp_path / "record.txt").symlink_to(victim)
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)   # as on Windows
    try:
        private.write_private(tmp_path / "record.txt", "x\n")
    except OSError as exc:
        assert exc.errno == errno.ELOOP, exc
    else:
        raise AssertionError("a linked record path was written without O_NOFOLLOW")
    assert victim.read_text() == "KEEP\n"


def test_control_a_new_record_file_is_written_once_linked(tmp_path):
    private.write_private(tmp_path / "record.txt", "x\n")
    assert (tmp_path / "record.txt").read_text() == "x\n" and os.stat(tmp_path / "record.txt").st_nlink == 1
