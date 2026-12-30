from ver.parse import parse


def _key(text):
    v = parse(text)
    return (v.major, v.minor, v.patch, v.pre, v.build)


def compare(a: str, b: str) -> int:
    ka, kb = _key(a), _key(b)
    return (ka > kb) - (ka < kb)


def newest(versions):
    return max(versions, key=_key)
