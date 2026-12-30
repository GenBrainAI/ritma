from rpkg.retrying import retry


class TransientError(Exception):
    pass


@retry(times=2, exceptions=(TransientError,), backoff=0.5)
def fetch(transport, url):
    return transport(url)
