from evlog.parse import parse_log
from evlog.replay import balance, ordered

LOG = """
# id | ts | kind | amount
e3 | 2024-10-2 9:00 | withdraw | 30
e1 | 2024-3-9 7:05 | deposit | 50
e2 | 2024-3-10 12:00 | deposit | 20
"""


def test_time_order_with_unpadded_timestamps():
    assert [e.id for e in ordered(parse_log(LOG))] == ["e1", "e2", "e3"]


def test_hours_are_not_padded_either():
    log = "a | 2024-1-1 10:00 | deposit | 1\nb | 2024-1-1 9:00 | deposit | 1\n"
    assert [e.id for e in ordered(parse_log(log))] == ["b", "a"]


def test_balance():
    assert balance(parse_log(LOG)) == 40


def test_retried_event_applies_once():
    assert balance(parse_log(LOG + "e2 | 2024-3-10 12:00 | deposit | 20\n")) == 40


def test_overdraft_is_skipped():
    log = "a | 2024-1-1 9:00 | deposit | 10\nb | 2024-1-2 9:00 | withdraw | 25\nc | 2024-1-3 9:00 | withdraw | 4\n"
    assert balance(parse_log(log)) == 6
