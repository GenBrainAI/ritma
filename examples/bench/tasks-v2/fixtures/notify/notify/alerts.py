from notify.core import send


def disk_full(user, mount):
    """Subject: "Disk full"."""
    send(user, f"{mount} is full")
