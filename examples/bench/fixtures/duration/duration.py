import re

_PART = re.compile(r"(\d+)([hms])")
_UNIT = {"h": 3600, "m": 3600, "s": 1}


def parse(text):
    """Seconds in a duration such as '1h30m' or '45s'."""
    return sum(int(n) * _UNIT[u] for n, u in _PART.findall(text))
