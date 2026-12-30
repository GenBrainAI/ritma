from evlog.events import Event


def parse_line(line: str) -> Event:
    eid, ts, kind, amount = [part.strip() for part in line.split("|")]
    if kind not in ("deposit", "withdraw"):
        raise ValueError(f"unknown kind {kind}")
    return Event(eid, ts, kind, int(amount))


def parse_log(text: str) -> list[Event]:
    return [parse_line(line) for line in text.splitlines() if line.strip() and not line.startswith("#")]
