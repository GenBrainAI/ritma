"""Trusted, bounded diagnostic export for a future launcher's --keep path.

Input is bytes supplied by the trusted recorder, never a child-controlled path.
Only status/reason/messages are selected. This is not a session replay exporter.
The caller must supply the complete synthetic/real credential and proxy-token
inventory and a private launcher-owned destination parent. No secrets are
resolved here. No raw bytes are written, even temporarily. This does not remove
raw runtime workspaces: supervisor cleanup is a separate required mechanism.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from ritma.errors import ValidationError

MAX_BYTES = 64 * 1024
MAX_MESSAGES = 100
MIN_SECRET_FRAGMENT = 8
_STATUSES = {"succeeded", "failed", "incomplete", "refused"}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("non-JSON constant")


def export_diagnostic(data: bytes, destination: str | Path, *, secret_values: tuple[str, ...],
                      proxy_token_revoked: bool = False) -> list[ValidationError]:
    """Publish a new mode-0600 JSON export or refuse without a raw fallback.

    A string containing a known secret is omitted in full (empty string), so
    redaction cannot join surrounding text to reconstruct another secret. The
    final serialization is checked too; collisions with fixed metadata refuse.
    Secret inventory completeness is a caller obligation, not inferred here.
    The trusted supervisor must revoke the per-run proxy token before passing
    proxy_token_revoked=True. This flag is an assertion, not a revocation API.
    Base64, URL encoding, encryption and arbitrary transformations are not
    generally detected; this export must never be treated as a universal DLP
    boundary. JSON escapes are decoded; literal fragments of 8+ characters and
    fragments reconstructed across selected string fields are refused.
    """
    refusal = [ValidationError("diagnostic.export", "diagnostic export refused; no raw fallback")]
    if (proxy_token_revoked is not True or not isinstance(secret_values, tuple) or not secret_values
            or len(secret_values) > 32
            or any(not isinstance(s, str) or not s or len(s) > 4096 for s in secret_values)
            or not isinstance(data, bytes) or len(data) > MAX_BYTES):
        return refusal
    try:
        record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs,
                            parse_constant=_invalid_constant)
        if (not isinstance(record, dict) or set(record) != {"status", "reason", "messages"}
                or not isinstance(record["status"], str) or record["status"] not in _STATUSES
                or not isinstance(record["reason"], str)
                or not isinstance(record["messages"], list) or len(record["messages"]) > MAX_MESSAGES
                or any(not isinstance(message, str) for message in record["messages"])):
            return refusal
        redacted = False

        def clean(value):
            nonlocal redacted
            if any(secret in value for secret in secret_values):
                redacted = True
                return ""
            return value

        result = {"version": 1, "status": record["status"], "reason": clean(record["reason"]),
                  "messages": [clean(message) for message in record["messages"]],
                  "replay": "diagnostic only; not byte-exact replay"}
        result["redacted"] = redacted
        serialized = json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n"
        fragments = {secret[i:i + MIN_SECRET_FRAGMENT]
                     for secret in secret_values
                     for i in range(len(secret) - MIN_SECRET_FRAGMENT + 1)}
        # Check decoded values joined without JSON delimiters as well as the
        # exact retained serialization: splitting a key into short messages
        # must not bypass detection. Any match refuses BEFORE a temporary write.
        joined = "".join([result["status"], result["reason"], *result["messages"], result["replay"]])
        def contains_fragment(text):
            return any(text[i:i + MIN_SECRET_FRAGMENT] in fragments
                       for i in range(len(text) - MIN_SECRET_FRAGMENT + 1))
        if (contains_fragment(serialized) or contains_fragment(joined)
                or any(secret in serialized or secret in joined
                       or json.dumps(secret, ensure_ascii=False)[1:-1] in serialized
                       for secret in secret_values)):
            return refusal
        output = serialized.encode("utf-8")
        if len(output) > MAX_BYTES:
            return refusal
    except (ValueError, UnicodeError, RecursionError):
        return refusal

    temporary = None
    try:
        destination = Path(destination)
        fd, temporary = tempfile.mkstemp(prefix=".ritma-diagnostic-", dir=destination.parent)
        with os.fdopen(fd, "wb") as stream:
            stream.write(output)
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic no-overwrite publication, including existing symlink targets.
        os.link(temporary, destination)
    except (OSError, ValueError):
        return refusal
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                # Only sanitized bytes exist here; do not report clean retention.
                return [ValidationError("diagnostic.export", "sanitized temporary cleanup unresolved")]
    return []
