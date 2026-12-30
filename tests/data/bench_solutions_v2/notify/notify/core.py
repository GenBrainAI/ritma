from dataclasses import dataclass

OUTBOX = []  # (user, Message); tests read it


@dataclass(frozen=True)
class Message:
    subject: str
    body: str


def send(user, message):
    if not isinstance(message, Message):
        raise TypeError("send() takes a notify.core.Message")
    OUTBOX.append((user, message))
