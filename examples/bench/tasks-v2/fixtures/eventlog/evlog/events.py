from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    id: str
    ts: str
    kind: str  # deposit | withdraw
    amount: int
