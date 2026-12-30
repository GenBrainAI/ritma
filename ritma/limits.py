"""The launcher's run limits that upstream does not enforce itself. Data only; nothing is run here.

``StepLimit`` reads deepseek-harness's headless ``--json`` stream one line at a time and counts the
``{"type": "status", "phase": "step_start"}`` events (packages/bundle/headless/src/json-stream.ts:263-265 at pin
687f282). It answers "stop" when the (N+1)th step starts, and keeps answering it. The launcher then ends
the run, and the run store records it as failed with this reason.

What it cannot promise: the (N+1)th step has already STARTED when its event arrives, so its model request
may already be in flight. It bounds the steps that complete, not the requests sent. A hard budget needs an
upstream limit.
"""
from __future__ import annotations

import json
from typing import Iterable

MAX_LINE = 32 * 1024  # upstream caps one event line at 32 KiB; a longer line is not a status event


class StepLimit:
    def __init__(self, max_steps: int) -> None:
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1:
            raise ValueError(f"max_steps must be an integer of at least 1, got {max_steps!r}")
        self.max_steps, self.steps, self.reason = max_steps, 0, None

    def feed(self, line: str) -> str:
        """'continue' or 'stop' after one stream line. Lines that are not a step_start status never count."""
        if self.reason is None and _is_step_start(line):
            self.steps += 1
            if self.steps > self.max_steps:
                self.reason = f"max_steps: step {self.steps} started, the limit is {self.max_steps}"
        return "continue" if self.reason is None else "stop"


def _is_step_start(line: str) -> bool:
    if len(line.encode("utf-8")) > MAX_LINE:
        return False
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return False
    return isinstance(event, dict) and event.get("type") == "status" and event.get("phase") == "step_start"


def scan(lines: Iterable[str], max_steps: int) -> tuple[int, int | None]:
    """(step_start events seen, index of the line that said stop, or None). For tests and replays."""
    limit, stop_at = StepLimit(max_steps), None
    for index, line in enumerate(lines):
        if limit.feed(line) == "stop" and stop_at is None:
            stop_at = index
    return limit.steps, stop_at


BUDGET_REASON = "max_tokens: budget reached"
UNKNOWN_REASON = "max_tokens: usage unreported"


class TokenLimit:
    """Token budget counter over deepseek-harness's headless ``--json`` stream.

    Sums inputTokens + outputTokens + cacheReadTokens + cacheWriteTokens (pin 687f282 names) of each ``{"type": "status", "phase": "step_end"}`` event across all turns.
    Stops at total >= max_tokens. Missing, malformed or oversize usage stops the run as UNKNOWN spend: the known
    total stays a lower bound and no exact overshoot is claimed. The terminal state is sticky.

    What it does not promise: it counts a step only once it has ended. A request already in flight, or a step
    that starts after the stop, is not stopped here. The one-step overshoot bound in ``record()`` is the policy
    text, not a measured execution guarantee; the launcher must demonstrate it before it claims it.
    """

    def __init__(self, max_tokens: int) -> None:
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
            raise ValueError(f"max_tokens must be an integer of at least 1, got {max_tokens!r}")
        self.max_tokens = max_tokens
        self.total_tokens = 0
        self.usage_unknown = False
        self.reason = None

    def feed(self, line: str) -> str:
        """'continue' or 'stop' after one stream line."""
        if self.reason is not None:
            return "stop"
        if not isinstance(line, str):
            return self._unknown()
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return self._unknown()
        if not isinstance(event, dict):
            return self._unknown()
        # Classify by type first: a line that is not a step_end carries no spend, whatever its size.
        if event.get("type") != "status" or event.get("phase") != "step_end":
            return "continue"
        # An oversize step_end cannot be trusted as a complete usage record: unknown spend.
        if len(line.encode("utf-8")) > MAX_LINE:
            return self._unknown()
        spent = _step_tokens(event.get("usage"))
        if spent is None:
            return self._unknown()
        self.total_tokens += spent
        if self.total_tokens >= self.max_tokens:
            self.reason = BUDGET_REASON
            return "stop"
        return "continue"

    def record(self) -> dict:
        """A fresh JSON-safe snapshot. Changing it does not change the counter."""
        if self.usage_unknown:
            overshoot = None
        else:
            overshoot = max(0, self.total_tokens - self.max_tokens)
        # The one-step bound holds only while usage is known; after unknown spend it is not claimed.
        bound = None if self.usage_unknown else 1
        return {
            "max_tokens": self.max_tokens,
            "total_tokens": self.total_tokens,
            "usage_unknown": self.usage_unknown,
            "overshoot_tokens": overshoot,
            "overshoot_bound_steps": bound,
            "reason": self.reason,
        }

    def _unknown(self) -> str:
        self.usage_unknown = True
        self.reason = UNKNOWN_REASON
        return "stop"


USAGE_FIELDS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens")  # pin 687f282 step/end keys


def _step_tokens(usage) -> int | None:
    """Sum of all four usage fields as non-negative integers. None when any is absent or invalid.

    Cache read and cache write are spend, so a cache-only step still counts.
    A missing cache field is refused like any other invalid one: the total would otherwise be a silent lower bound.
    """
    if not isinstance(usage, dict):
        return None
    total = 0
    for key in USAGE_FIELDS:
        value = usage.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        total += value
    return total
