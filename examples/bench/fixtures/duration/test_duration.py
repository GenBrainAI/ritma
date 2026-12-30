from duration import parse


def test_hours():
    assert parse("2h") == 7200


def test_minutes():
    assert parse("1h30m") == 5400


def test_seconds():
    assert parse("1m5s") == 65
