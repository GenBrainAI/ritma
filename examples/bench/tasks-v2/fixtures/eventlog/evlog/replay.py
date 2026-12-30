from evlog.events import Event


def ordered(events: list[Event]) -> list[Event]:
    return sorted(events, key=lambda e: e.ts)


def balance(events: list[Event]) -> int:
    total = 0
    for event in ordered(events):
        if event.kind == "deposit":
            total += event.amount
        else:
            total -= event.amount
    return total
