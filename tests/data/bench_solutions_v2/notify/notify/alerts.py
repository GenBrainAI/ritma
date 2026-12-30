from notify.core import Message, send


def disk_full(user, mount):
    """Subject: "Disk full"."""
    send(user, Message("Disk full", f"{mount} is full"))
