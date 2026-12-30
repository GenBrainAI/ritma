from sched.dates import add_days, add_months


def next_run(rule, last):
    """rule: "daily", "weekly" or "monthly"; the next run after `last` (a date)."""
    if rule == "daily":
        return add_days(last, 1)
    if rule == "weekly":
        return add_days(last, 7)
    if rule == "monthly":
        return add_months(last, 1)
    raise ValueError(f"unknown rule {rule}")


def runs(rule, first, count):
    out, current = [first], first
    for _ in range(count - 1):
        current = next_run(rule, current)
        out.append(current)
    return out
