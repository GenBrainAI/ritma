import re
from dataclasses import dataclass

_V = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")


@dataclass(frozen=True)
class Version:
    major: str
    minor: str
    patch: str
    pre: str = ""
    build: str = ""


def parse(text: str) -> Version:
    m = _V.match(text.strip())
    if not m:
        raise ValueError(f"not a version: {text!r}")
    return Version(m.group(1), m.group(2), m.group(3), m.group(4) or "", m.group(5) or "")
