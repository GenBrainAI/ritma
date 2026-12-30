"""Synthetic secrets only; real Linux filesystem export/readback controls."""
import importlib
import json

import pytest

KEY = "synthetic-provider-key-8472"
TOKEN = "synthetic-proxy-token-9361"


def export(data, path, secrets=(KEY, TOKEN)):
    return importlib.import_module("ritma.diagnostic_export").export_diagnostic(data, path, secret_values=secrets, proxy_token_revoked=True)


def payload(**changes):
    record = {"status": "incomplete", "reason": "output_limit", "messages": ["ordinary diagnostic"]}
    record.update(changes)
    return json.dumps(record).encode()


def test_ordinary_text_export_is_readable_and_private(tmp_path):
    dest = tmp_path / "diagnostic.json"
    assert export(payload(), dest) == []
    saved = json.loads(dest.read_bytes())
    assert saved["messages"] == ["ordinary diagnostic"]
    assert saved["redacted"] is False
    assert saved["replay"] == "diagnostic only; not byte-exact replay"
    assert dest.stat().st_mode & 0o777 == 0o600
    assert list(tmp_path.iterdir()) == [dest]


def test_canaries_removed_from_success_error_and_retained_bytes(tmp_path):
    for status in ("succeeded", "failed", "incomplete", "refused"):
        dest = tmp_path / (status + ".json")
        assert export(payload(status=status, reason=KEY, messages=["error " + TOKEN, "ordinary"]), dest) == []
        raw = dest.read_bytes()
        assert KEY.encode() not in raw and TOKEN.encode() not in raw
        saved = json.loads(raw)
        assert saved["reason"] == "" and saved["messages"] == ["", "ordinary"]
        assert saved["redacted"] is True
    assert len(list(tmp_path.iterdir())) == 4  # no raw/temp diagnostic retained


def test_json_escaped_secret_is_decoded_before_redaction(tmp_path):
    dest = tmp_path / "out"
    data = payload(messages=[KEY]).replace(b"synthetic", b"\\u0073ynthetic")
    assert export(data, dest) == []
    assert json.loads(dest.read_bytes())["messages"] == [""]


@pytest.mark.parametrize("changes", [
    {"status": "future"}, {"status": KEY}, {"messages": "not a list"},
    {"messages": [True]}, {"messages": {"key": KEY}}, {"reason": None},
    {"raw_transcript": KEY}, {KEY: "secret as field"},
])
def test_invalid_or_unselected_fields_refuse_without_raw_fallback(tmp_path, changes):
    dest = tmp_path / "out"
    errors = export(payload(**changes), dest)
    assert errors and KEY not in str(errors)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("data", [b"broken", b"\xff", b"[]", b'{"status":"failed","status":"succeeded"}', b'{"status":NaN}'])
def test_invalid_serialization_refuses(tmp_path, data):
    assert export(data, tmp_path / "out")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("secrets", [(), ("",), (None,), ("x" * 4097,), "not-a-secret-list"])
def test_invalid_redaction_inventory_refuses(tmp_path, secrets):
    assert export(payload(), tmp_path / "out", secrets)
    assert not list(tmp_path.iterdir())


def test_secret_colliding_with_fixed_metadata_refuses_export(tmp_path):
    assert export(payload(), tmp_path / "out", ("diagnostic",))
    assert not list(tmp_path.iterdir())


def test_bounds_refuse_without_retention(tmp_path):
    for data in (payload(messages=["a" * 65536]), payload(messages=["ok"] * 101)):
        assert export(data, tmp_path / "out")
        assert not list(tmp_path.iterdir())


def test_existing_file_and_symlink_are_never_overwritten(tmp_path):
    existing = tmp_path / "existing"
    existing.write_text("original")
    link = tmp_path / "link"
    link.symlink_to(existing)
    for path in (existing, link):
        assert export(payload(), path)
    assert existing.read_text() == "original" and link.is_symlink()
    assert set(tmp_path.iterdir()) == {existing, link}


def test_failed_publish_removes_sanitized_temp_file(tmp_path, monkeypatch):
    module = importlib.import_module("ritma.diagnostic_export")
    def fail(*args, **kwargs):
        raise OSError(KEY)
    monkeypatch.setattr(module.os, "link", fail)
    errors = export(payload(messages=[KEY]), tmp_path / "out")
    assert errors and KEY not in str(errors)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("messages", [
    [KEY[:12], KEY[12:]],
    [KEY[:22]],
    [KEY[i:i + 3] for i in range(0, len(KEY), 3)],
    [TOKEN[5:13]],
])
def test_r1_partial_or_split_secret_refuses_before_any_write(tmp_path, messages):
    dest = tmp_path / "out"
    errors = export(payload(messages=messages), dest)
    assert errors and not list(tmp_path.iterdir())
    assert KEY not in str(errors) and TOKEN not in str(errors)


def test_r1_split_across_reason_and_messages_refuses(tmp_path):
    errors = export(payload(reason=KEY[:6], messages=[KEY[6:12], KEY[12:]]), tmp_path / "out")
    assert errors and not list(tmp_path.iterdir())


@pytest.mark.parametrize("revoked", [False, None, 1, "yes"])
def test_export_requires_explicit_token_revocation_assertion(tmp_path, revoked):
    module = importlib.import_module("ritma.diagnostic_export")
    assert module.export_diagnostic(payload(), tmp_path / "out", secret_values=(KEY, TOKEN),
                                    proxy_token_revoked=revoked)
    assert not list(tmp_path.iterdir())
