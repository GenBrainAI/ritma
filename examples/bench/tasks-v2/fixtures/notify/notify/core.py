OUTBOX = []  # (user, text); tests read it


def send(user, text):
    OUTBOX.append((user, text))
