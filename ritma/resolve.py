"""Resolve a validated data-only patch against its registered base."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from ritma.errors import ValidationError
from ritma.loader import load
from ritma.registry import registry
from ritma.schema import validate


def resolve(text: str) -> tuple[dict[str, Any] | None, list[ValidationError]]:
    """Return a full base-shaped manifest, or field-specific validation errors."""
    patch, errors = load(text)
    if not errors:
        errors = validate(patch)
    if errors:
        return None, errors

    path = registry().base_path(patch["base"])
    try:
        base, errors = load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None, [ValidationError("base", "cannot read registered base")]
    if not errors:
        errors = validate(base, is_base=True)
    if errors:
        return None, [ValidationError("base", str(error)) for error in errors]

    # Components replace whole values; do not deep-merge nested mappings or lists.
    full = deepcopy(base)
    full.update({key: deepcopy(value) for key, value in patch.items() if key != "base"})
    errors = validate(full, is_base=True)
    return (None, errors) if errors else (full, [])
