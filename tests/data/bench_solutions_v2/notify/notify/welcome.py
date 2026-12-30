import notify.core


def welcome(user):
    """Subject: "Welcome"."""
    notify.core.send(user, notify.core.Message("Welcome", f"Hello {user}!"))
