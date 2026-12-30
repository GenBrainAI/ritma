"""Real filesystem/archive controls, no upstream execution or sandbox claim."""
import hashlib
import io
import os
from pathlib import Path
import tarfile

import pytest

from ritma import launcher_archive as archive, source


def fixture(tmp_path, monkeypatch, entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, kind, content in entries:
            info = tarfile.TarInfo(name)
            info.type = kind
            info.mode = 0o7777
            if kind == tarfile.REGTYPE:
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
            else:
                info.linkname = content.decode()
                tar.addfile(info)
    data = buf.getvalue()
    path = tmp_path / "source.tgz"
    path.write_bytes(data)
    monkeypatch.setattr(source, "ARCHIVE_SHA256", hashlib.sha256(data).hexdigest())
    return path


def extract(path, parent):
    return archive.extract_source(path, parent, commit=source.COMMIT)


def test_positive_extracts_private_data_without_executing(tmp_path, monkeypatch):
    path = fixture(tmp_path, monkeypatch, [("src/file", tarfile.REGTYPE, b"ordinary text")])
    tree, errors = extract(path, tmp_path)
    assert not errors
    assert (tree / "src/file").read_bytes() == b"ordinary text"
    assert tree.stat().st_mode & 0o777 == 0o700
    assert (tree / "src/file").stat().st_mode & 0o7777 == 0o600


@pytest.mark.parametrize("name,kind,payload", [
    ("../outside", tarfile.REGTYPE, b"bad"),
    ("/outside", tarfile.REGTYPE, b"bad"),
    ("src/../../outside", tarfile.REGTYPE, b"bad"),
    ("src/./file", tarfile.REGTYPE, b"bad"),
    ("src//file", tarfile.REGTYPE, b"bad"),
    ("C:/outside", tarfile.REGTYPE, b"bad"),
    ("src\\outside", tarfile.REGTYPE, b"bad"),
    ("src/link", tarfile.SYMTYPE, b"../../outside"),
    ("src/link", tarfile.LNKTYPE, b"src/file"),
    ("src/fifo", tarfile.FIFOTYPE, b""),
    ("src/device", tarfile.CHRTYPE, b""),
])
def test_unsafe_members_refuse_without_writing(tmp_path, monkeypatch, name, kind, payload):
    path = fixture(tmp_path, monkeypatch, [("src/good", tarfile.REGTYPE, b"ok"), (name, kind, payload)])
    before = set(tmp_path.iterdir())
    tree, errors = extract(path, tmp_path)
    assert tree is None and errors[0].path == "source.archive"
    assert set(tmp_path.iterdir()) == before
    assert not (tmp_path / "outside").exists()


def test_changed_digest_refuses_before_parsing_or_creating(tmp_path, monkeypatch):
    path = fixture(tmp_path, monkeypatch, [("file", tarfile.REGTYPE, b"ok")])
    path.write_bytes(b"changed")
    tree, errors = extract(path, tmp_path)
    assert tree is None and source.ARCHIVE_SHA256 in str(errors)
    assert list(tmp_path.iterdir()) == [path]


def test_input_replaced_after_hash_does_not_change_extracted_bytes(tmp_path, monkeypatch):
    path = fixture(tmp_path, monkeypatch, [("file", tarfile.REGTYPE, b"verified")])
    real_hash = hashlib.sha256
    def replace(data):
        path.write_bytes(b"replacement never consumed")
        return real_hash(data)
    monkeypatch.setattr(archive.hashlib, "sha256", replace)
    tree, errors = extract(path, tmp_path)
    assert not errors and (tree / "file").read_bytes() == b"verified"


@pytest.mark.parametrize("bound", ["compressed", "expanded", "members"])
def test_resource_bounds(tmp_path, monkeypatch, bound):
    path = fixture(tmp_path, monkeypatch, [("file", tarfile.REGTYPE, b"a" * 1000)])
    if bound == "compressed":
        monkeypatch.setattr(source, "MAX_ARCHIVE_BYTES", 1)
    elif bound == "expanded":
        monkeypatch.setattr(archive, "MAX_TAR_BYTES", 1)
    else:
        monkeypatch.setattr(archive, "MAX_MEMBERS", 0)
    assert extract(path, tmp_path)[0] is None
    assert list(tmp_path.iterdir()) == [path]


def test_symlink_and_fifo_inputs_refuse(tmp_path, monkeypatch):
    path = fixture(tmp_path, monkeypatch, [("file", tarfile.REGTYPE, b"ok")])
    link = tmp_path / "link"
    link.symlink_to(path)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for candidate in (link, fifo):
        tree, errors = extract(candidate, tmp_path)
        assert tree is None and errors


def test_duplicate_and_parent_file_conflicts_leave_no_partial_tree(tmp_path, monkeypatch):
    for names in (("same", "same"), ("parent", "parent/child")):
        path = fixture(tmp_path, monkeypatch, [(name, tarfile.REGTYPE, b"ok") for name in names])
        tree, errors = extract(path, tmp_path)
        assert tree is None and errors
        assert list(tmp_path.iterdir()) == [path]


def test_wrong_pin_refused_before_open(tmp_path):
    tree, errors = archive.extract_source(tmp_path / "missing", tmp_path, commit="changed")
    assert tree is None and errors[0].path == "source.commit"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("data", [b"not gzip", b"\x1f\x8b\x08\x00" + b"\x00" * 50])
def test_invalid_compression_with_matching_digest_refuses(tmp_path, monkeypatch, data):
    path = tmp_path / "invalid"
    path.write_bytes(data)
    monkeypatch.setattr(source, "ARCHIVE_SHA256", hashlib.sha256(data).hexdigest())
    tree, errors = extract(path, tmp_path)
    assert tree is None and errors
    assert list(tmp_path.iterdir()) == [path]


def test_caller_tar_cap_refuses_before_staging_and_accepts_at_boundary(tmp_path, monkeypatch):
    import gzip
    path = fixture(tmp_path, monkeypatch, [("file", tarfile.REGTYPE, b"ok")])
    size = len(gzip.decompress(path.read_bytes()))
    tree, errors = archive.extract_source(path, tmp_path, commit=source.COMMIT, max_tar_bytes=size - 1)
    assert tree is None and errors[0].path == "source.archive"
    assert list(tmp_path.iterdir()) == [path]
    tree, errors = archive.extract_source(path, tmp_path, commit=source.COMMIT, max_tar_bytes=size)
    assert not errors and (tree / "file").read_bytes() == b"ok"


@pytest.mark.parametrize("cap", [0, -1, True, 1.5, "1024"])
def test_invalid_caller_tar_cap_refuses_before_open(tmp_path, cap):
    tree, errors = archive.extract_source(tmp_path / "missing", tmp_path,
                                          commit=source.COMMIT, max_tar_bytes=cap)
    assert tree is None and errors[0].path == "source.max_tar_bytes"
    assert not list(tmp_path.iterdir())
