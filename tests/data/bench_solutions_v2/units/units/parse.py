import re

from units.table import UNITS

_QUANTITY = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*([A-Za-z]+)\s*$")


def parse(text):
    match = _QUANTITY.match(text)
    if not match or match.group(2) not in UNITS:
        raise ValueError(f"not a quantity: {text!r}")
    return float(match.group(1)), match.group(2)
