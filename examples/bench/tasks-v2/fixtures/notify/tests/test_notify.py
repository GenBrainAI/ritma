import pytest

from notify import alerts, core, digest, welcome


@pytest.fixture(autouse=True)
def clean():
    core.OUTBOX.clear()


def test_send_takes_a_message():
    core.send("ann", core.Message("Hi", "there"))
    user, msg = core.OUTBOX[0]
    assert user == "ann" and (msg.subject, msg.body) == ("Hi", "there")


def test_send_refuses_a_plain_string():
    with pytest.raises(TypeError):
        core.send("ann", "hello")
    assert core.OUTBOX == []


def test_every_caller_sends_a_message():
    alerts.disk_full("bo", "/data")
    digest.daily("cy", ["a", "b"])
    welcome.welcome("di")
    got = [(u, m.subject, m.body) for u, m in core.OUTBOX]
    assert got == [("bo", "Disk full", "/data is full"), ("cy", "Daily digest", "- a\n- b"),
                   ("di", "Welcome", "Hello di!")]
