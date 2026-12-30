"""Bounded, withholding SSE validator for the trusted credential proxy."""
import json
import math

MAX_STREAM_BYTES = 256 * 1024
MAX_EVENT_BYTES = 64 * 1024
MAX_EVENTS = 1024
MAX_DEPTH = 64
_ERROR = 'launcher.proxy.stream: refused'
# Leaves whose string values are model text; their wire-order union is scanned
# too, so a credential split across content, reasoning and tool arguments is caught.
TEXT_LEAVES = frozenset(('content', 'reasoning_content', 'arguments'))


class SSEGuard:
    """Release canonical events only at clean EOF; never forward from feed."""

    def __init__(self, *, secrets):
        self._terminal = False
        self._buffer = bytearray()
        self._event_bytes = 0
        self._line_bytes = 0
        self._line_cr = False
        self._secrets = tuple(secrets)
        if not all(isinstance(s, str) and s for s in self._secrets):
            self._refuse()

    def __repr__(self):
        return '<SSEGuard>'

    def abort(self):
        self._terminal = True
        self._buffer.clear()
        self._secrets = ()

    def _refuse(self):
        self.abort()
        raise ValueError(_ERROR) from None

    def feed(self, chunk):
        if (self._terminal or not isinstance(chunk, bytes)
                or len(self._buffer) + len(chunk) > MAX_STREAM_BYTES):
            self._refuse()
        for byte in chunk:
            self._event_bytes += 1
            if self._event_bytes > MAX_EVENT_BYTES:
                self._refuse()
            if byte == 10:
                if self._line_bytes == 0 or (self._line_bytes == 1 and self._line_cr):
                    self._event_bytes = 0
                self._line_bytes = 0
                self._line_cr = False
            else:
                self._line_bytes += 1
                self._line_cr = byte == 13
        self._buffer.extend(chunk)
        return b''

    def _scan(self, text):
        for secret in self._secrets:
            if secret in text or any(secret[i:i + 8] in text
                                     for i in range(len(secret) - 7)):
                raise ValueError

    def _scan_concatenated(self, by_path, wire, model_text, keys):
        # Three joins, each catching a different split shape:
        # per JSON path (array indices dropped) so metadata such as id, object
        # or model between content pieces cannot break a reconstruction; the
        # wire-order union of every string value so a split across paths
        # (for example content plus legacy choices[].text) is caught; and the
        # wire-order union of model-text leaves.
        for path_values in by_path.values():
            self._scan(''.join(path_values))
        self._scan(''.join(wire))
        # Kept: model text split across content and reasoning_content with
        # non-text fields between the pieces is caught by no other join
        # (pinned by test_text_leaves_split_across_paths_with_interleaved_fields_refuse).
        self._scan(''.join(model_text))
        self._scan(''.join(keys))

    def _strings(self, value, depth, path, by_path, wire, model_text, keys):
        if isinstance(value, (dict, list)):
            if depth > MAX_DEPTH:
                raise ValueError
            if isinstance(value, dict):
                for key, child in value.items():
                    self._scan(key)
                    keys.append(key)
                    self._strings(child, depth + 1, path + (key,), by_path,
                                  wire, model_text, keys)
            else:
                for child in value:
                    self._strings(child, depth + 1, path, by_path,
                                  wire, model_text, keys)
        elif isinstance(value, str):
            self._scan(value)
            by_path.setdefault(path, []).append(value)
            wire.append(value)
            if path and path[-1] in TEXT_LEAVES:
                model_text.append(value)
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError

    def finish(self):
        if self._terminal:
            self._refuse()
        # Catch parse errors without retaining their input-bearing exception as
        # the public exception context. Only a fixed refusal crosses this seam.
        failed = False
        result = None
        try:
            result = self._parse()
        except (ValueError, UnicodeError, RecursionError, OverflowError):
            failed = True
        if failed:
            self._refuse()
        self.abort()
        return result

    def _parse(self):
        raw = bytes(self._buffer)
        text = raw.decode('utf-8', errors='strict')
        self._scan(text)
        text = text.replace('\r\n', '\n')
        if '\r' in text or not text.endswith('\n\n'):
            raise ValueError
        frames = text[:-2].split('\n\n')
        by_path, wire, model_text, keys, output = {}, [], [], [], []
        done = False
        count = 0
        for frame in frames:
            if done or len(frame.encode('utf-8')) + 2 > MAX_EVENT_BYTES:
                raise ValueError
            lines = frame.split('\n')
            data = []
            for line in lines:
                if line == 'data':
                    data.append('')
                elif line.startswith('data:'):
                    field = line[5:]
                    data.append(field[1:] if field.startswith(' ') else field)
                else:
                    raise ValueError
            payload = '\n'.join(data)
            if payload == '[DONE]':
                done = True
                output.append(b'data: [DONE]\n\n')
                continue
            count += 1
            if count > MAX_EVENTS:
                raise ValueError
            value = json.loads(payload, object_pairs_hook=_unique,
                               parse_constant=_reject_constant)
            if not isinstance(value, dict):
                raise ValueError
            self._strings(value, 1, (), by_path, wire, model_text, keys)
            output.append(b'data: ' + json.dumps(value, ensure_ascii=False,
                          allow_nan=False, separators=(',', ':')).encode('utf-8') + b'\n\n')
        if not done:
            raise ValueError
        self._scan_concatenated(by_path, wire, model_text, keys)
        return b''.join(output)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError
