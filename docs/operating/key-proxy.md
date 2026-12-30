# Operating the key proxy

The proxy is a Python component, not a running service or a
launcher command. See the [implementation](../../ritma/key_proxy.py) and the
[SSE guard](../../ritma/sse_guard.py).

## Start and stop

A trusted host calls `KeyProxy(resolved_key, trusted_transport).start()`. The
constructor binds an ephemeral IPv4 port on `127.0.0.1`; `start()` starts its
server thread. `proxy.address` gives `(host, port)` and `proxy.token` gives the
fresh per-run bearer. There is no key-file or environment fallback. Resolve the
credential reference only after sandbox readiness; keep the resolved key in the
trusted host, never in a manifest, child environment, command line or log.

For a local mechanism exercise, this complete example uses a synthetic key and
an in-memory transport; it makes no provider request and launches no child:

```python
import http.client
from ritma.key_proxy import KeyProxy


def fixture_transport(body, authorization, timeout):
    return 200, b'{"answer":"fixture"}'


proxy = KeyProxy("synthetic-provider-key", fixture_transport).start()
connection = http.client.HTTPConnection(*proxy.address, timeout=5)
try:
    connection.request("POST", "/chat/completions", b"{}", {
        "Authorization": "Bearer " + proxy.token,
        "Content-Type": "application/json",
    })
    response = connection.getresponse()
    assert response.status == 200
    assert response.read() == b'{"answer":"fixture"}'
finally:
    connection.close()
    if not proxy.stop():
        raise RuntimeError("proxy cleanup unresolved")
```

The package transport `deepseek_transport` fixes the destination to
`https://api.deepseek.com:443/chat/completions`, verifies TLS and injects the
provider bearer. It does not follow redirects or use proxy environment variables.
A transport is trusted host code, never a manifest callback. It must honor the
supplied timeout and cancellation. Selecting this helper does not establish real
provider or sandbox acceptance.

The client sends `POST /chat/completions` with exactly one each of `Host`
(`127.0.0.1:<port>`), `Authorization` (`Bearer <per-run token>`), `Content-Length`
and `Content-Type` (`application/json`). The body must be a UTF-8 JSON object;
`stream`, if present, must be a boolean. The original request target is checked:
`//chat/completions`, query strings and absolute URLs are refused, even if an HTTP
parser would normalize them. Client destination and authorization headers are not
forwarded to the provider.

Always call `stop()` in cleanup. It closes the listener and clears its key/token
references on success; this is not a guarantee of secure memory erasure. A false
return records `cleanup_unresolved`: the caller must record an unresolved
operation and must not report run success or recycle the run tree. A stopped or
already-started instance cannot restart; create a new instance for another run.

## Fixed refusals and bounds

HTTP refusals have the JSON form `{"error": "<reason>"}`. A disconnected or timed
out socket may close without delivering a JSON response; read the event history
as well as the client response.

| HTTP status | Exact reason | Trigger |
|---|---|---|
| 400 | `invalid_request` | Malformed HTTP/unsupported method; missing or duplicate required headers; wrong Host, original target or content type; transfer/content encoding; invalid length syntax. |
| 403 | `access_denied` | Bearer does not match the per-run token. |
| 413 | `body_limit` | Declared request body exceeds 262144 bytes. |
| 400 | `invalid_body` | Invalid UTF-8/JSON, duplicate JSON keys, nonstandard constants, short body, non-object body or nonboolean `stream`. |
| 429 | `request_limit` | Accepted request count reaches the configured cap (default and maximum 50). |
| 503 | `stopped` | Stop observed during request handling; new connections after close may simply fail. |
| 502 | `upstream_refused` | Transport exception/deadline, non-200 upstream, wrong response type, response over 262144 bytes, invalid JSON/SSE or credential echo. |

The package transport also refuses wrong/duplicate response content type,
unaccepted or duplicate content encoding, duplicate content length, conflicting
transfer encoding and content length, or a content-length mismatch. These become
`upstream_refused`, without exposing an upstream body or exception.

Each connection has a five-second absolute request deadline, including input,
transport and response handling. The server handles requests serially. A transport
attempt consumes the request budget even if it fails; pre-transport validation
refusals do not. The proxy keeps at most 100 fixed entries in `proxy.events`:
HTTP reason codes above, `forwarded`, `request_failed`, and `cleanup_unresolved`.
`forwarded` is appended only after the downstream write succeeds. This bounded
in-memory history is not a persistent run store; the caller must integrate it
with its recorder without logging raw credentials, requests or responses.

Construction/start failures are `ValueError` with these exact messages:

- `model.credential: valid resolved reference required` — key must be a string
  of 8–4096 printable ASCII characters, excluding spaces.
- `launcher.proxy: trusted transport required` — transport is not callable.
- `launcher.proxy: invalid request bound` — cap is not an integer in 1–50.
- `launcher.proxy: cannot restart` — instance was started or closed.

Socket binding failures may raise OS errors. The standalone SSE guard raises
`ValueError('launcher.proxy.stream: refused')`; the HTTP proxy maps this to
`502` / `upstream_refused`.

## Buffered SSE

With `"stream": true`, the transport reads the complete bounded upstream body.
The guard releases canonical `data:` events only after clean EOF and a terminal
`data: [DONE]` event. `feed()` releases no bytes. JSON responses are also buffered.
This prevents a credential-bearing prefix from escaping before a later refusal,
but delays the first downstream token until the whole response completes. Long
streams can hit the same five-second deadline or 256 KiB response bound. This is
not live token streaming.

The guard accepts LF or CRLF framing and data-only events containing JSON objects,
followed by `[DONE]`. It rejects invalid UTF-8, comments/other SSE fields,
malformed/incomplete frames, missing or repeated `[DONE]`, trailing events,
duplicate JSON keys, nonfinite numbers and non-object JSON. Bounds are 256 KiB
per stream, 64 KiB per event, 1024 JSON events and container depth 64. It scans
raw text, decoded string values and keys, and separately concatenates values and
keys across events. A full provider key/per-run token or any eight-character
substring of either refuses the whole response. These checks can reject benign
matching text and do not detect every possible encoding or encryption of a secret.

## Acceptance still outside this component

Merged code does not establish a macOS jail, actual-child isolation, pinned-adapter
compatibility, real-provider acceptance, launcher integration, or persistent
session/store/replay integration. Buffered streaming is the current implementation.
This guide does not enable the runtime.
