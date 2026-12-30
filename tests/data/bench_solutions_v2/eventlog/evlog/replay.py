from datetime import datetime

from evlog.events import Event


def _when(event: Event) -> datetime:
    return datetime.strptime(event.ts, "%Y-%m-%d %H:%M")


def ordered(events: list[Event]) -> list[Event]:
    return sorted(events, key=_when)


def balance(events: list[Event]) -> int:
    total, seen = 0, set()
    for event in ordered(events):
        if event.id in seen:
            continue
        seen.add(event.id)
        if event.kind == "deposit":
            total += event.amount
        elif total >= event.amount:
            total -= event.amount
    return total
