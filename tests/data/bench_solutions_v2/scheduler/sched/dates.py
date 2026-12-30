from datetime import date, timedelta

from sched.calendar_utils import days_in_month


def add_days(d, n):
    return d + timedelta(days=n)


def add_months(d, n):
    """The same day n months later; a day the target month lacks becomes its last day."""
    index = d.year * 12 + (d.month - 1) + n
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(d.day, days_in_month(year, month)))
