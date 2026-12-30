"""The scrub opens read-only folders under out/ to rewrite
a token, so
- where chmod(follow_symlinks=False) is not implemented, it falls back to a plain chmod of a folder lstat showed is
  a real folder (it was a silent no-op);
- each folder's original mode is restored after the scrub, on every exit path (evidence metadata);
- a folder with no read or search bit (000) is opened before it is listed, so a token under it is scrubbed too.
"""
import os
from pathlib import Path
import stat
import sys

import pytest

from ritma import bench

TOKEN = "sk-ant-oat01-" + "m" * 40
LOGIN = {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def tree(tmp_path, sub_mode):
    out = tmp_path / "out"
    sub = out / "sub"
    sub.mkdir(parents=True)
    (sub / "stream.jsonl").write_text("token " + TOKEN)
    sub.chmod(sub_mode)
    return out, sub


def opened(sub):
    sub.chmod(0o755)
    return (sub / "stream.jsonl").read_text()


@pytest.mark.skipif(sys.platform == 'darwin', reason='a Mac has the no-follow chmod; the other way goes through /proc')
def test_no_follow_chmod_not_implemented_falls_back_to_a_plain_chmod(tmp_path, monkeypatch):
    out, sub = tree(tmp_path, 0o555)
    real = os.chmod

    def no_follow_missing(path, m, *args, follow_symlinks=True, **kw):
        if not follow_symlinks:
            raise NotImplementedError("chmod: follow_symlinks unavailable on this platform")
        return real(path, m, *args, **kw)
    monkeypatch.setattr(bench.os, "chmod", no_follow_missing)
    bench._scrub(out, LOGIN)
    assert TOKEN not in opened(sub)


def test_the_original_folder_modes_are_restored(tmp_path):
    out, sub = tree(tmp_path, 0o555)
    before = mode(out)
    bench._scrub(out, LOGIN)
    after = (mode(out), mode(sub))
    assert TOKEN not in opened(sub)
    assert after == (before, 0o555)


def test_modes_are_restored_when_the_scrub_raises(tmp_path, monkeypatch):
    out, sub = tree(tmp_path, 0o555)
    monkeypatch.setattr(bench.secrets, "token_hex", lambda n: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        bench._scrub(out, LOGIN)
    restored = mode(sub)
    sub.chmod(0o755)
    assert restored == 0o555


def test_a_token_under_a_000_folder_is_scrubbed_and_the_folder_is_000_again(tmp_path):
    out, sub = tree(tmp_path, 0o000)
    bench._scrub(out, LOGIN)
    restored = mode(sub)
    assert restored == 0o000
    assert TOKEN not in opened(sub)


def test_known_negative_a_normal_tree_keeps_its_modes(tmp_path):
    out, sub = tree(tmp_path, 0o750)
    before = (mode(out), mode(sub))
    bench._scrub(out, LOGIN)
    assert (mode(out), mode(sub)) == before
    assert TOKEN not in (sub / "stream.jsonl").read_text()
