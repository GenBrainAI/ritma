from ver.parse import parse


def _ident(part):
    return (0, int(part), "") if part.isdigit() else (1, 0, part)


def _key(text):
    v = parse(text)
    core = (int(v.major), int(v.minor), int(v.patch))
    if not v.pre:
        return core + ((1,),)
    return core + ((0, tuple(_ident(p) for p in v.pre.split("."))),)


def compare(a: str, b: str) -> int:
    ka, kb = _key(a), _key(b)
    return (ka > kb) - (ka < kb)


def newest(versions):
    return max(versions, key=_key)
