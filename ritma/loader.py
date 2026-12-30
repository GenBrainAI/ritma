"""Loading a manifest as plain data.

A manifest is data only, so the loader refuses every explicit YAML tag (``!!python/object``,
``!!js``, ``!custom``, even ``!!str``) before anything is constructed. The source is first
walked as parser events, which carry no objects; only a document with no tags is then
handed to ``yaml.safe_load``. Duplicate keys are refused too, since the last one would
otherwise win silently, and so are aliases (``*ref``), which can expand a small file into
a huge document.

Booleans follow YAML 1.2: only ``true``/``false``. So ``on: pre_tool`` in a hook keeps the
key ``on`` instead of turning it into ``True``, and ``no``/``off`` stay strings.
"""

from __future__ import annotations

import re
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any

import yaml

from ritma.errors import ValidationError

_STANDARD_PREFIX = "tag:yaml.org,2002:"
# A manifest is small data. Both bounds are checked before anything is constructed: the size first,
# then the depth while the parser events are walked, stopping at the first level too deep. Without
# them, 500 levels crashed with RecursionError and 5000 (10 KB) took over a minute.
MAX_BYTES = 256 * 1024
MAX_DEPTH = 64


class _DataLoader(yaml.SafeLoader):
    """SafeLoader with YAML 1.2 booleans. Only ever sees documents with no explicit tags."""


_DataLoader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != _STANDARD_PREFIX + "bool"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_DataLoader.add_implicit_resolver(
    _STANDARD_PREFIX + "bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


def _show_tag(tag: str) -> str:
    return "!!" + tag[len(_STANDARD_PREFIX):] if tag.startswith(_STANDARD_PREFIX) else tag


@dataclass
class _Frame:
    kind: str  # "map" or "seq"
    path: str
    index: int = 0  # next sequence index
    expect_key: bool = True  # map: the next node is a key
    key: str = "?"  # map: the key of the value being read
    keys: set[str] = field(default_factory=set)


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _scan(text: str) -> list[ValidationError]:
    """Errors for explicit tags and duplicate keys, each at its field path."""
    errors: list[ValidationError] = []
    stack: list[_Frame] = []
    for event in yaml.parse(text, Loader=yaml.SafeLoader):
        if not isinstance(event, (yaml.NodeEvent, yaml.CollectionEndEvent)):
            continue
        if isinstance(event, yaml.CollectionEndEvent):
            stack.pop()
            if stack and stack[-1].kind == "map" and stack[-1].expect_key is None:
                stack[-1].expect_key = False  # a complex key ended; its value is next
            continue

        line = event.start_mark.line + 1
        path, is_key = _node_path(stack, event)
        if isinstance(event, yaml.AliasEvent):
            errors.append(ValidationError(path or f"line {line}", f"YAML alias *{event.anchor} is not allowed (line {line}); write the value out"))
        tag = getattr(event, "tag", None)
        if tag is not None:
            where = path or f"line {line}"
            errors.append(ValidationError(where, f"YAML tag {_show_tag(tag)} is not allowed (line {line}); a manifest is data only"))

        if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)) and len(stack) >= MAX_DEPTH:
            errors.append(ValidationError(path or f"line {line}", f"nesting deeper than {MAX_DEPTH} levels (line {line})"))
            return errors  # stop here: walking on is what made deep input slow
        if isinstance(event, yaml.MappingStartEvent):
            stack.append(_Frame("map", path))
        elif isinstance(event, yaml.SequenceStartEvent):
            stack.append(_Frame("seq", path))
        elif is_key and isinstance(event, yaml.ScalarEvent):
            frame = stack[-1]
            if event.value in frame.keys:
                errors.append(ValidationError(_join(frame.path, event.value), f"duplicate key (line {line})"))
            frame.keys.add(event.value)
    return errors


def _node_path(stack: list[_Frame], event: yaml.NodeEvent) -> tuple[str, bool]:
    """(path of this node, whether it is a mapping key); advances the parent frame."""
    if not stack:
        return "", False
    frame = stack[-1]
    if frame.kind == "seq":
        path = f"{frame.path}[{frame.index}]"
        frame.index += 1
        return path, False
    if frame.expect_key:
        is_scalar = isinstance(event, yaml.ScalarEvent)
        frame.key = event.value if is_scalar else "?"
        path = _join(frame.path, frame.key)
        # A complex key is a collection: its end event, not the next node, ends the key.
        frame.expect_key = False if is_scalar else None
        return path, True
    frame.expect_key = True
    return _join(frame.path, frame.key), False


def read_limited(path, limit: int = MAX_BYTES) -> str:
    """A file's text, reading at most ``limit + 1`` bytes: an oversize file is refused, never read whole."""
    with open(path, "rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{Path(path).name}: over the {limit}-byte limit")
    return raw.decode("utf-8")


def load(text: str) -> tuple[Any, list[ValidationError]]:
    """(data, errors). Data is None whenever errors is not empty."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        return None, [ValidationError("", f"manifest is over the {MAX_BYTES}-byte limit")]
    try:
        errors = _scan(text)
        if errors:
            return None, errors
        return yaml.load(text, Loader=_DataLoader), []
    except RecursionError:  # pragma: no cover - the depth bound stops this first
        return None, [ValidationError("", f"nesting deeper than {MAX_DEPTH} levels")]
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}" if mark else "<root>"
        return None, [ValidationError(where, "invalid YAML: " + ("; ".join(filter(None, (getattr(exc, "context", None), getattr(exc, "problem", None)))) or str(exc)))]
