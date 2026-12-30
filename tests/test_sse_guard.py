"""What the SSE guard must refuse and let through."""
import importlib
import json
import unittest

KEY = 'synthetic-provider-canary-39ad7820'
TOKEN = 'synthetic-run-bearer-63bf915a'


def event(value):
    return b'data: ' + json.dumps(value).encode() + b'\n\n'


DONE = b'data: [DONE]\n\n'
ERROR = 'launcher.proxy.stream: refused'


class SSEGuardContracts(unittest.TestCase):
    def setUp(self):
        self.mod = importlib.import_module('ritma.sse_guard')

    def guard(self):
        return self.mod.SSEGuard(secrets=(KEY, TOKEN))

    def consume(self, body, width=1):
        guard = self.guard()
        for offset in range(0, len(body), width):
            self.assertEqual(guard.feed(body[offset:offset + width]), b'')
        return guard.finish()

    def refuse(self, body):
        with self.assertRaisesRegex(ValueError, r'^launcher\.proxy\.stream:') as caught:
            self.consume(body)
        self.assertEqual(str(caught.exception), ERROR)

    def test_ordinary_utf8_is_withheld_then_released(self):
        value = {'choices': [{'delta': {'content': 'hello café'}}]}
        raw = ('data: ' + json.dumps(value, ensure_ascii=False) + '\r\n\r\n').encode() + DONE
        output = self.consume(raw)
        self.assertTrue(output.endswith(DONE))
        self.assertEqual(json.loads(output.split(b'\n\n')[0][6:]), value)

    def test_network_chunk_boundaries_do_not_change_result(self):
        body = event({'choices': [], 'usage': {'total_tokens': 1}}) + DONE
        self.assertEqual(self.consume(body, 1), self.consume(body, 17))

    def test_split_credentials_across_events_and_json_escapes_refuse(self):
        for secret in (KEY, TOKEN):
            with self.subTest(secret_kind='synthetic'):
                fragments = [secret[i:i + 5] for i in range(0, len(secret), 5)]
                self.assertTrue(all(len(part) < 8 for part in fragments))
                body = b''.join(event({'choices': [{'delta': {'content': part}}]})
                                for part in fragments) + DONE
                self.refuse(body)
                escaped = ''.join('\\u%04x' % ord(c) for c in secret)
                self.refuse(('data: {"x":"' + escaped + '"}\n\n').encode() + DONE)
                self.refuse(event({'x': secret[2:10]}) + DONE)

    def test_text_leaves_split_across_paths_with_interleaved_fields_refuse(self):
        # Only the model-text join catches this: content and reasoning_content
        # are different JSON paths, and a non-text id sits between the pieces,
        # so neither the per-path join nor the wire-order join reconstructs KEY.
        # Removing the model-text join makes this test pass the secret through.
        fragments = [KEY[i:i + 6] for i in range(0, 24, 6)]
        self.assertTrue(all(len(part) < 8 for part in fragments))
        body = b''.join([
            event({'choices': [{'delta': {'content': fragments[0]}}]}),
            event({'id': 'zz'}),
            event({'choices': [{'delta': {'reasoning_content': fragments[1]}}]}),
            event({'id': 'zz'}),
            event({'choices': [{'delta': {'content': fragments[2]}}]}),
            event({'id': 'zz'}),
            event({'choices': [{'delta': {'reasoning_content': fragments[3]}}]}),
        ]) + DONE
        self.refuse(body)

    def test_terminal_marker_and_eof_are_required(self):
        for body in (event({}), event({}) + b'data: [DONE]',
                     event({}) + DONE + event({}), DONE + DONE):
            with self.subTest(body=body):
                self.refuse(body)

    def test_malformed_or_unsupported_data_refuses(self):
        for bad in (b'data: {"x":1,"x":2}\n\n', b'data: {"x":NaN}\n\n',
                    b'data: []\n\n', b'data: {"x":"\xff"}\n\n',
                    b'event: message\ndata: {}\n\n', b': comment\n\n'):
            with self.subTest(body=bad):
                self.refuse(bad + DONE)

    def test_event_and_total_byte_bounds(self):
        self.refuse(event({'x': 'a' * self.mod.MAX_EVENT_BYTES}) + DONE)
        block = event({'x': 'a' * 1024})
        self.refuse(block * (self.mod.MAX_STREAM_BYTES // len(block) + 1) + DONE)

    def test_abort_discards_and_prevents_reuse(self):
        guard = self.guard()
        self.assertEqual(guard.feed(event({'x': 'ordinary'})), b'')
        guard.abort()
        self.assert_terminal(guard)

    def test_ordinary_multi_event_values_are_released(self):
        body = b''.join(event({'choices': [{'delta': {'content': part}}]})
                        for part in ('hello', ' kind', ' world')) + DONE
        self.assertTrue(self.consume(body).endswith(DONE))

    def test_event_count_boundary(self):
        # MAX_EVENTS counts JSON data events; DONE is the separate terminator.
        self.assertTrue(self.consume(event({}) * self.mod.MAX_EVENTS + DONE,
                                     4096).endswith(DONE))
        self.refuse(event({}) * (self.mod.MAX_EVENTS + 1) + DONE)

    def test_depth_boundary(self):
        # Root object is depth 1; scalar values do not add container depth.
        value = {'x': 'ordinary'}
        for _ in range(self.mod.MAX_DEPTH - 1):
            value = {'x': value}
        self.assertTrue(self.consume(event(value) + DONE).endswith(DONE))
        self.refuse(event({'x': value}) + DONE)

    def assert_terminal(self, guard):
        for operation in (lambda: guard.feed(DONE), guard.finish):
            with self.assertRaises(ValueError) as caught:
                operation()
            self.assertEqual(str(caught.exception), ERROR)

    def test_success_and_refusal_prevent_reuse(self):
        guard = self.guard()
        guard.feed(event({}) + DONE)
        guard.finish()
        self.assert_terminal(guard)
        guard = self.guard()
        with self.assertRaises(ValueError) as caught:
            guard.feed(b'data: []\n\n' + DONE)
            guard.finish()
        self.assertEqual(str(caught.exception), ERROR)
        self.assert_terminal(guard)

    def test_multiline_data_and_numeric_overflow(self):
        self.assertTrue(self.consume(b'data: {\ndata: "x": "ordinary"}\n\n' + DONE).endswith(DONE))
        for bad in (b'data: {"x": 1e999}\n\n',
                    b'data: {"x": "\\ud800"}\n\n'):
            self.refuse(bad + DONE)

    def test_incomplete_event_bound_is_enforced_during_feed(self):
        guard = self.guard()
        with self.assertRaises(ValueError) as caught:
            guard.feed(b'data: ' + b'a' * self.mod.MAX_EVENT_BYTES)
        self.assertEqual(str(caught.exception), ERROR)
        self.assert_terminal(guard)
        self.assertEqual(repr(guard), '<SSEGuard>')

    def test_split_keys_across_events_refuse(self):
        ordinary = b''.join(event({part: 'ordinary'}) for part in ('alpha', 'bravo', 'charlie')) + DONE
        self.assertTrue(self.consume(ordinary).endswith(DONE))
        for secret in (KEY, TOKEN):
            with self.subTest(secret_kind='synthetic'):
                parts = [secret[i:i + 5] for i in range(0, len(secret), 5)]
                self.assertTrue(all(len(part) < 8 for part in parts))
                self.refuse(b''.join(event({part: 'ordinary'}) for part in parts) + DONE)

    def realistic(self, delta, index=0):
        # Provider chunk shape: per-event metadata sits between the text pieces.
        return event({'id': 'chatcmpl-9x', 'object': 'chat.completion.chunk',
                      'model': 'deepseek-chat', 'system_fingerprint': 'fp_0a1b',
                      'choices': [{'index': index, 'delta': delta}]})

    def test_realistic_ordinary_chunks_are_released(self):
        body = b''.join(self.realistic({'content': p}) for p in ('hello', ' kind', ' world'))
        self.assertTrue(self.consume(body + DONE).endswith(DONE))

    def test_realistic_chunks_split_credentials_refuse_on_each_text_path(self):
        # Known-negative: metadata values between pieces must not hide a split credential.
        shapes = {
            'content': lambda p: {'content': p},
            'reasoning_content': lambda p: {'reasoning_content': p},
            'tool_arguments': lambda p: {'tool_calls': [{'index': 0, 'function': {'arguments': p}}]},
        }
        for secret in (KEY, TOKEN):
            parts = [secret[i:i + 5] for i in range(0, len(secret), 5)]
            self.assertTrue(all(len(part) < 8 for part in parts))
            for name, shape in shapes.items():
                with self.subTest(secret_kind='synthetic', path=name):
                    self.refuse(b''.join(self.realistic(shape(p)) for p in parts) + DONE)

    def test_realistic_split_outside_text_leaves_refuses(self):
        # Known-negative: a split on a non-text path (legacy choices[].text,
        # or an unknown delta field) must be caught by the per-path join alone.
        shapes = {
            'choices_text': lambda p: {'choices': [{'index': 0, 'text': p}]},
            'delta_foo': lambda p: {'choices': [{'index': 0, 'delta': {'foo': p}}]},
        }
        for secret in (KEY, TOKEN):
            parts = [secret[i:i + 5] for i in range(0, len(secret), 5)]
            self.assertTrue(all(len(part) < 8 for part in parts))
            for name, shape in shapes.items():
                with self.subTest(secret_kind='synthetic', path=name):
                    body = b''.join(event({'id': 'chatcmpl-9x', 'object': 'chat.completion.chunk',
                                           'model': 'deepseek-chat', 'system_fingerprint': 'fp_0a1b',
                                           **shape(p)}) for p in parts) + DONE
                    self.refuse(body)

    def test_split_credential_across_content_and_reasoning_refuses(self):
        parts = [KEY[i:i + 5] for i in range(0, len(KEY), 5)]
        body = b''.join(self.realistic({'content' if i % 2 else 'reasoning_content': p})
                        for i, p in enumerate(parts)) + DONE
        self.refuse(body)

    def test_exact_event_byte_boundary(self):
        # Include framing and UTF-8 bytes, rather than counting characters.
        for suffix in ('', 'é'):
            overhead = len(('data: {"x":"' + suffix + '"}\n\n').encode())
            frame = ('data: {"x":"' + 'a' * (self.mod.MAX_EVENT_BYTES - overhead)
                     + suffix + '"}\n\n').encode()
            self.assertEqual(len(frame), self.mod.MAX_EVENT_BYTES)
            self.assertTrue(self.consume(frame + DONE, 4096).endswith(DONE))
            self.refuse(frame[:-4] + b'a' + frame[-4:] + DONE)

    def test_bare_split_across_content_and_non_text_path_refuses(self):
        # This once got through: bare events with no metadata. Content pieces
        # (per-path join is clean) interleaved with legacy choices[].text pieces
        # (a non-text path). Only the all-values wire-order scan joins them.
        parts = [KEY[i:i + 5] for i in range(0, len(KEY), 5)]
        body = b''.join(
            event({'choices': [{'index': 0, 'delta': {'content': p}}]}) if i % 2 == 0
            else event({'choices': [{'index': 0, 'text': p}]})
            for i, p in enumerate(parts)) + DONE
        self.refuse(body)
        # Control: the same credential split over content pieces only is refused too.
        self.refuse(b''.join(event({'choices': [{'index': 0, 'delta': {'content': p}}]})
                             for p in parts) + DONE)
        # Control: ordinary text on the same two paths is released.
        ordinary = b''.join(
            event({'choices': [{'index': 0, 'delta': {'content': 'hello'}}]}) if i % 2 == 0
            else event({'choices': [{'index': 0, 'text': ' world'}]})
            for i in range(4)) + DONE
        self.assertTrue(self.consume(ordinary).endswith(DONE))
