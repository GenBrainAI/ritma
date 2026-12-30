from datetime import date

from sched.dates import add_months
from sched.rules import next_run, runs


def test_daily_and_weekly():
    assert next_run("daily", date(2024, 12, 31)) == date(2025, 1, 1)
    assert next_run("weekly", date(2024, 2, 26)) == date(2024, 3, 4)


def test_monthly_simple():
    assert next_run("monthly", date(2024, 5, 15)) == date(2024, 6, 15)


def test_monthly_rolls_the_year():
    assert next_run("monthly", date(2024, 12, 10)) == date(2025, 1, 10)
    assert add_months(date(2024, 11, 5), 14) == date(2026, 1, 5)


def test_month_end_is_clamped():
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert add_months(date(2023, 1, 31), 1) == date(2023, 2, 28)
    assert add_months(date(2024, 3, 31), 1) == date(2024, 4, 30)


def test_going_back():
    assert add_months(date(2024, 3, 31), -1) == date(2024, 2, 29)
    assert add_months(date(2024, 1, 15), -1) == date(2023, 12, 15)


def test_runs_keep_stepping_from_the_clamped_date():
    assert runs("monthly", date(2024, 1, 31), 3) == [date(2024, 1, 31), date(2024, 2, 29), date(2024, 3, 29)]
