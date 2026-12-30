"""The token counter alone; not a proof about the launcher or about real spending."""
import json
import unittest


CACHE_READ = "cacheReadTokens"  # pinned deepseek-harness 687f282 json-stream.ts step/end usage keys
CACHE_WRITE = "cacheWriteTokens"


def end(input_tokens=2, output_tokens=3, *, cache_read=0, cache_write=0, turn=1, step=1, **extra):
    usage = dict(inputTokens=input_tokens, outputTokens=output_tokens,
                 **{CACHE_READ: cache_read, CACHE_WRITE: cache_write})
    return json.dumps(dict(type="status", phase="step_end", turn=turn, step=step, usage=usage, **extra))


class TokenLimitContracts(unittest.TestCase):
    def setUp(self):
        from ritma.limits import TokenLimit
        self.counter_type = TokenLimit

    def counter(self, budget=10):
        return self.counter_type(budget)

    def test_sums_input_and_output_across_steps_not_last_step(self):
        counter = self.counter()
        self.assertEqual(counter.feed(end(2, 3)), "continue")
        self.assertEqual(counter.total_tokens, 5)
        self.assertEqual(counter.feed(end(1, 4)), "stop")
        self.assertEqual(counter.total_tokens, 10)
        self.assertEqual(counter.reason, "max_tokens: budget reached")

    def test_total_survives_step_and_turn_boundaries(self):
        counter = self.counter()
        self.assertEqual(counter.feed(end(1, 2, turn=1, step=1)), "continue")
        self.assertEqual(counter.total_tokens, 3)
        self.assertEqual(counter.feed(end(2, 2, turn=1, step=2)), "continue")
        self.assertEqual(counter.total_tokens, 7)
        self.assertEqual(counter.feed(end(1, 2, turn=2, step=1)), "stop")
        self.assertEqual(counter.total_tokens, 10)
        self.assertEqual(counter.reason, "max_tokens: budget reached")

    def test_below_budget_and_zero_usage_continue(self):
        counter = self.counter()
        for line in (end(0, 0), end(3, 1), end(0, 0), end(2, 3)):
            self.assertEqual(counter.feed(line), "continue")
        self.assertEqual(counter.total_tokens, 9)
        self.assertIsNone(counter.reason)

    def test_one_token_budget_stops_after_first_completed_step(self):
        counter = self.counter(1)
        self.assertEqual(counter.feed(end(3, 4)), "stop")
        self.assertEqual(counter.total_tokens, 7)
        self.assertEqual(counter.record(), {
            "max_tokens": 1, "total_tokens": 7, "usage_unknown": False,
            "overshoot_tokens": 6, "overshoot_bound_steps": 1,
            "reason": "max_tokens: budget reached",
        })

    def test_exact_boundary_has_no_overshoot(self):
        counter = self.counter()
        self.assertEqual(counter.feed(end(4, 6)), "stop")
        self.assertEqual(counter.record()["overshoot_tokens"], 0)

    def test_missing_usage_stops_and_records_unknown_not_zero(self):
        counter = self.counter()
        self.assertEqual(counter.feed(end(2, 3)), "continue")
        self.assertEqual(counter.feed('{"type":"status","phase":"step_end"}'), "stop")
        self.assertEqual(counter.record(), {
            "max_tokens": 10, "total_tokens": 5, "usage_unknown": True,
            "overshoot_tokens": None, "overshoot_bound_steps": None,
            "reason": "max_tokens: usage unreported",
        })

    def test_invalid_usage_is_unknown_spend(self):
        base = dict(inputTokens=1, outputTokens=1, **{CACHE_READ: 0, CACHE_WRITE: 0})
        bad = lambda **kw: dict(base, **kw)
        for usage in (None, {}, [], "CANARY", {"inputTokens": 1},
                      {"outputTokens": 1}, {"inputTokens": True, "outputTokens": 1},
                      {"inputTokens": 1, "outputTokens": -1},
                      {"inputTokens": 1.5, "outputTokens": 1},
                      {"inputTokens": 1, "outputTokens": "CANARY"},
                      {"inputTokens": 1, "outputTokens": 1},  # cache fields absent: fail closed
                      bad(**{CACHE_READ: -1}), bad(**{CACHE_WRITE: -1}),
                      bad(**{CACHE_READ: True}), bad(**{CACHE_WRITE: False}),
                      bad(**{CACHE_READ: 2.5}), bad(**{CACHE_WRITE: "CANARY"}),
                      bad(**{CACHE_READ: None}), bad(**{CACHE_WRITE: [1]})):
            with self.subTest(usage=usage):
                counter = self.counter()
                line = json.dumps(dict(type="status", phase="step_end", usage=usage))
                self.assertEqual(counter.feed(line), "stop")
                self.assertEqual(counter.reason, "max_tokens: usage unreported")
                self.assertTrue(counter.record()["usage_unknown"])
                self.assertNotIn("CANARY", json.dumps(counter.record()))

    def test_cache_only_step_counts_toward_budget(self):
        counter = self.counter(1000)
        self.assertEqual(counter.feed(end(0, 0, cache_read=500, cache_write=500)), "stop")
        self.assertEqual(counter.total_tokens, 1000)
        self.assertEqual(counter.reason, "max_tokens: budget reached")

    def test_four_field_total_across_turn_boundary(self):
        counter = self.counter(100)
        self.assertEqual(counter.feed(end(2, 3, cache_read=5, cache_write=4, turn=1, step=1)), "continue")
        self.assertEqual(counter.total_tokens, 14)
        self.assertEqual(counter.feed(end(1, 2, cache_read=13, cache_write=6, turn=2, step=1)), "continue")
        self.assertEqual(counter.total_tokens, 36)
        self.assertIsNone(counter.reason)

    def test_cache_fields_each_count_once_at_threshold(self):
        counter = self.counter(10)
        self.assertEqual(counter.feed(end(1, 1, cache_read=4, cache_write=3)), "continue")
        self.assertEqual(counter.total_tokens, 9)
        self.assertEqual(counter.feed(end(0, 0, cache_write=1)), "stop")
        self.assertEqual(counter.total_tokens, 10)
        self.assertEqual(counter.record()["overshoot_tokens"], 0)

    def test_only_status_step_end_accounts_usage(self):
        counter = self.counter()
        for event in (
            dict(type="status", phase="step_start", usage=dict(inputTokens=99, outputTokens=99)),
            dict(type="status", phase="turn_end"),
            dict(type="text", text=end(99, 99)),
            dict(type="tool_result", phase="step_end"),
            dict(type="final", usage=dict(inputTokens=99, outputTokens=99)),
        ):
            self.assertEqual(counter.feed(json.dumps(event)), "continue")
        self.assertEqual(counter.total_tokens, 0)
        self.assertEqual(counter.feed(end(4, 6)), "stop")

    def test_terminal_state_never_accounts_later_steps(self):
        for terminal in (end(10, 0), '{"type":"status","phase":"step_end"}'):
            with self.subTest(terminal=terminal):
                counter = self.counter()
                self.assertEqual(counter.feed(terminal), "stop")
                record = counter.record()
                for line in (end(900, 900), end(0, 0), '{"type":"final"}'):
                    self.assertEqual(counter.feed(line), "stop")
                    self.assertEqual(counter.record(), record)

    def test_invalid_budget_refused(self):
        for budget in (0, -1, True, False, 1.5, "10", None):
            with self.subTest(budget=budget):
                with self.assertRaises(ValueError):
                    self.counter(budget)

    def test_record_is_a_snapshot(self):
        counter = self.counter()
        counter.feed(end())
        record = counter.record()
        record["total_tokens"] = -99
        self.assertEqual(counter.total_tokens, 5)
        self.assertEqual(counter.record()["total_tokens"], 5)

    def test_malformed_or_oversize_stream_fails_closed(self):
        from ritma.limits import MAX_LINE
        for line in ("not JSON", "[]", '"text"', "[" * 5000,
                     json.dumps(dict(type="status", phase="step_end", usage=dict(inputTokens=1, outputTokens=1,
                                     **{CACHE_READ: 0, CACHE_WRITE: 0}), pad="é" * MAX_LINE))):
            with self.subTest(line_length=len(line)):
                counter = self.counter()
                self.assertEqual(counter.feed(line), "stop")
                self.assertEqual(counter.reason, "max_tokens: usage unreported")
                self.assertTrue(counter.record()["usage_unknown"])

    def test_long_non_status_line_continues(self):
        # Failing-first: a >32 KiB non-step_end line is not spend
        # and must not stop the run as unreported usage. StepLimit already continues on it.
        from ritma.limits import MAX_LINE
        for line in (json.dumps(dict(type="text", text="é" * MAX_LINE)),
                     json.dumps(dict(type="tool_result", phase="step_end", output="x" * (MAX_LINE + 1)))):
            with self.subTest(line_length=len(line)):
                counter = self.counter()
                self.assertEqual(counter.feed(line), "continue")
                self.assertIsNone(counter.reason)
                self.assertFalse(counter.record()["usage_unknown"])
                self.assertEqual(counter.total_tokens, 0)
                self.assertEqual(counter.feed(end(4, 6)), "stop")
                self.assertEqual(counter.reason, "max_tokens: budget reached")


class PinnedEmitterShape(unittest.TestCase):
    """Failing-first: the pinned deepseek-harness 687f282 json-stream.ts (step/end, lines 279-285)
    emits usage keys cacheReadTokens and cacheWriteTokens, and omits them when the provider did not report them.
    The counter must read that shape. Control: the same stream with the names the pin never emits is refused."""

    def setUp(self):
        from ritma.limits import TokenLimit
        self.counter_type = TokenLimit

    def pinned_end(self, **usage):
        return json.dumps(dict(type="status", phase="step_end", turn=1, step=1, usage=usage))

    def test_pinned_names_count_all_four_fields(self):
        counter = self.counter_type(100)
        line = self.pinned_end(inputTokens=2, outputTokens=3, cacheReadTokens=4, cacheWriteTokens=5)
        self.assertEqual(counter.feed(line), "continue")
        self.assertFalse(counter.usage_unknown)
        self.assertEqual(counter.total_tokens, 14)

    def test_pinned_names_threshold_stops_at_budget(self):
        counter = self.counter_type(14)
        line = self.pinned_end(inputTokens=2, outputTokens=3, cacheReadTokens=4, cacheWriteTokens=5)
        self.assertEqual(counter.feed(line), "stop")
        self.assertEqual(counter.reason, "max_tokens: budget reached")

    def test_control_pin_omitted_cache_fields_fail_closed(self):
        # The pin drops cache keys it did not receive; absent cache is unknown spend (the strict default).
        counter = self.counter_type(100)
        self.assertEqual(counter.feed(self.pinned_end(inputTokens=2, outputTokens=3)), "stop")
        self.assertTrue(counter.usage_unknown)

    def test_control_legacy_names_are_not_the_pin(self):
        # Known-negative: the names the pin never emits are not spend; the step is unknown, not counted.
        counter = self.counter_type(100)
        legacy = json.dumps(dict(type="status", phase="step_end", usage=dict(
            inputTokens=2, outputTokens=3, cacheReadInputTokens=4, cacheCreationInputTokens=5)))
        self.assertEqual(counter.feed(legacy), "stop")
        self.assertTrue(counter.usage_unknown)
