"""_keep made the copy's folder before it opened and checked the source folder. When the
source folder could not be opened (mode 000) or was not the folder listed, the name was reported as not kept, but an
empty folder of that name stayed in the evidence, and the final loop set it to 000. A folder named as not kept must
be absent from the copy. Controls: a readable sibling folder is still copied whole, and the unreadable one is named.
"""
import os
from pathlib import Path

import pytest

from ritma import bench


@pytest.fixture
def ws(tmp_path):
    ws = tmp_path / "ws"
    (ws / "ok").mkdir(parents=True)
    (ws / "ok" / "a.txt").write_text("kept")
    (ws / "zero").mkdir()
    (ws / "zero" / "b.txt").write_text("hidden")
    yield ws
    for path in (ws / "zero", tmp_path / "kept" / "zero", tmp_path / "moved"):
        if path.is_dir() and not path.is_symlink():
            os.chmod(path, 0o700)


def test_an_unreadable_folder_is_named_and_absent_from_the_copy(ws, tmp_path):
    os.chmod(ws / "zero", 0)
    kept = tmp_path / "kept"
    unkept = bench._keep(ws, kept)
    assert unkept == ["zero"]
    assert (kept / "ok" / "a.txt").read_text() == "kept"            # control: a readable folder is copied
    assert sorted(os.listdir(kept)) == ["ok"], "an unkept folder must not be left in the copy"


def test_a_folder_replaced_after_listing_is_named_and_absent_from_the_copy(ws, tmp_path, monkeypatch):
    real, top, done = bench._scan, os.stat(ws), []

    def scan(fd):
        listing = real(fd)
        info = os.fstat(fd)
        if not done and (info.st_dev, info.st_ino) == (top.st_dev, top.st_ino):
            done.append(1)     # a leftover process puts another folder in zero's place after the top listing
            os.rename(ws / "zero", tmp_path / "moved")
            (ws / "zero").mkdir()
            (ws / "zero" / "c.txt").write_text("other")
        return listing

    monkeypatch.setattr(bench, "_scan", scan)
    kept = tmp_path / "kept"
    unkept = bench._keep(ws, kept)
    assert done and unkept == ["zero"]
    assert (kept / "ok" / "a.txt").read_text() == "kept"
    assert sorted(os.listdir(kept)) == ["ok"], "a folder that is not the one listed must not be left in the copy"
