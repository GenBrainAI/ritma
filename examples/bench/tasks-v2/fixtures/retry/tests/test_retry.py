import pytest

import rpkg.clock
from rpkg import retry
from rpkg.http import TransientError, fetch


@pytest.fixture
def sleeps(monkeypatch):
    waits = []
    monkeypatch.setattr(rpkg.clock, "sleep", waits.append)
    return waits


def flaky(failures, exc=ValueError):
    state = {"calls": 0}

    def fn():
        state["calls"] += 1
        if state["calls"] <= failures:
            raise exc(f"fail {state['calls']}")
        return "ok"
    return fn, state


def test_succeeds_after_retries(sleeps):
    fn, state = flaky(3)
    assert retry(times=3, backoff=1)(fn)() == "ok"
    assert state["calls"] == 4 and sleeps == [1, 2, 4]


def test_last_exception_propagates(sleeps):
    fn, state = flaky(10)
    with pytest.raises(ValueError, match="fail 3"):
        retry(times=2, backoff=0.5)(fn)()
    assert state["calls"] == 3 and sleeps == [0.5, 1.0]


def test_other_exceptions_are_not_retried(sleeps):
    fn, state = flaky(1, exc=KeyError)
    with pytest.raises(KeyError):
        retry(times=3, exceptions=(ValueError,))(fn)()
    assert state["calls"] == 1 and sleeps == []


def test_fetch(sleeps):
    calls = []

    def transport(url):
        calls.append(url)
        if len(calls) < 3:
            raise TransientError()
        return 200
    assert fetch(transport, "u") == 200 and sleeps == [0.5, 1.0]
