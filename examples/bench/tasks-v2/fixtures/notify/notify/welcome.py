import notify.core


def welcome(user):
    """Subject: "Welcome"."""
    notify.core.send(user, f"Hello {user}!")
