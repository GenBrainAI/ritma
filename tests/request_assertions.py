"""Safe projections for captured TLS requests; never return header values or bodies."""
from hashlib import sha256

REQUEST_HEADERS = frozenset({
    'host', 'authorization', 'content-type', 'accept', 'accept-encoding',
    'content-length',
})


def request_summary(capture, expected_header):
    path, host, header_value, body, method, header_names = capture
    return (method, path, host, header_names, sha256(body).hexdigest(),
            header_value == expected_header)
