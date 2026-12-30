"""The launcher's max_steps counter, read from upstream's headless --json stream (data only).

Upstream has no step limit, so the launcher counts the stream's
`{"type": "status", "phase": "step_start"}` events (packages/bundle/headless/src/json-stream.ts:263-265 at
pin 687f282) and says stop at the (N+1)th. The fixture stream follows those shapes; nothing is run here.
"""
from pathlib import Path

import pytest

from ritma.limits import MAX_LINE, StepLimit, scan

STREAM = (Path(__file__).parent / "data" / "deepseek-headless-stream.jsonl").read_text().splitlines()


def test_three_steps_under_a_limit_of_two_stop_at_the_third_start():
    steps, stop_at = scan(STREAM, 2)
    assert stop_at == STREAM.index('{"type":"status","phase":"step_start","turn":1,"step":3}')
    assert steps == 3


def test_a_limit_equal_to_the_steps_never_stops():
    assert scan(STREAM, 3) == (3, None)


def test_known_negative_only_status_step_start_counts():
    # The text event quotes a step_start object, and step_end/turn_start are statuses: none of them count.
    limit = StepLimit(1)
    for line in STREAM[:7]:  # up to and including the first step_end
        assert limit.feed(line) == "continue"
    assert limit.steps == 1


@pytest.mark.parametrize("line", ["not json", "[" * 5000 + "]" * 5000, "", '{"type":"status"}', "[]", '"x"'])
def test_garbage_lines_neither_crash_nor_count(line):
    limit = StepLimit(1)
    assert limit.feed(line) == "continue" and limit.steps == 0


def test_stop_is_sticky():
    limit = StepLimit(1)
    start = '{"type":"status","phase":"step_start","turn":1,"step":1}'
    assert [limit.feed(start), limit.feed(start), limit.feed('{"type":"final","text":""}')] == ["continue", "stop", "stop"]
    assert limit.reason == "max_steps: step 2 started, the limit is 1"


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "2"])
def test_a_limit_below_one_or_not_an_int_is_refused(bad):
    with pytest.raises(ValueError):
        StepLimit(bad)


@pytest.mark.parametrize("size", [MAX_LINE - 1, MAX_LINE, MAX_LINE + 1])
def test_stream_line_limit_counts_utf8_bytes(size):
    prefix = '{"type":"status","phase":"step_start","padding":"'
    remaining = size - len(prefix.encode("utf-8")) - 2
    line = prefix + "é" * (remaining // 2) + "x" * (remaining % 2) + '"}'
    assert len(line.encode("utf-8")) == size
    assert len(line) < MAX_LINE  # A character-count guard cannot detect the over-limit case.
    limit = StepLimit(1)
    assert limit.feed(line) == "continue"
    assert limit.steps == (1 if size <= MAX_LINE else 0)
