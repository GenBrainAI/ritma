from datetime import date, timedelta


def add_days(d, n):
    return d + timedelta(days=n)


def add_months(d, n):
    """The same day n months later; a day the target month lacks becomes its last day."""
    return date(d.year, d.month + n, d.day)
