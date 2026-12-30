"""Source checks do not install, parse, or execute untrusted archive content."""
import hashlib
import json

from ritma import source
from ritma.cli import main


def test_wrong_commit_refused_before_read(tmp_path):
    result, errors = source.verify_source(source.SOURCE_ID, tmp_path / 'absent', 'changed')
    assert result is None
    assert errors[0].path == 'source.commit'
    assert source.COMMIT in str(errors[0])


def test_unknown_or_versioned_source_refused(tmp_path):
    for name in ('unknown', 'deepseek-harness@unpinned'):
        result, errors = source.verify_source(name, tmp_path / 'absent', source.COMMIT)
        assert result is None
        assert errors[0].path == 'base'


def test_changed_bytes_and_missing_source_refused(tmp_path):
    archive = tmp_path / 'source.tar.gz'
    result, errors = source.verify_source(source.SOURCE_ID, archive, source.COMMIT)
    assert result is None and errors
    archive.write_bytes(b'not the pinned upstream')
    result, errors = source.verify_source(source.SOURCE_ID, archive, source.COMMIT)
    assert result is None
    assert source.COMMIT in str(errors[0])
    assert source.ARCHIVE_SHA256 in str(errors[0])


def test_matching_bytes_only_certify_integrity(tmp_path, monkeypatch, capsys):
    # Local fixed fixture exercises the contract without a network dependency;
    # the actual upstream archive is separately checked in the review evidence.
    payload = b'not executable: integrity check must not parse or run this'
    archive = tmp_path / 'fixture'
    archive.write_bytes(payload)
    monkeypatch.setattr(source, 'ARCHIVE_SHA256', hashlib.sha256(payload).hexdigest())
    assert main(['verify-source', source.SOURCE_ID, str(archive), '--commit', source.COMMIT]) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result['source_verified'] is True
    assert result['runtime_enabled'] is False
    assert output.err == ''
    archive.write_bytes(payload + b'tampered')
    assert main(['verify-source', source.SOURCE_ID, str(archive), '--commit', source.COMMIT]) == 1
    output = capsys.readouterr()
    assert output.out == ''
    assert 'source.archive' in output.err


def test_symlink_and_oversize_refused(tmp_path, monkeypatch):
    archive = tmp_path / 'archive'
    archive.write_bytes(b'ab')
    link = tmp_path / 'link'
    link.symlink_to(archive)
    result, errors = source.verify_source(source.SOURCE_ID, link, source.COMMIT)
    assert result is None and errors
    monkeypatch.setattr(source, 'MAX_ARCHIVE_BYTES', 1)
    result, errors = source.verify_source(source.SOURCE_ID, archive, source.COMMIT)
    assert result is None and 'limit' in str(errors[0])
