from notify import core as transport


def daily(user, items):
    """Subject: "Daily digest"."""
    body = "\n".join(f"- {item}" for item in items)
    transport.send(user, transport.Message("Daily digest", body))
