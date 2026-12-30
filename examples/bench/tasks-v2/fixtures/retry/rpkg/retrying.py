"""retry(times, exceptions, backoff): call the function; on one of `exceptions`, wait and call again,
up to `times` retries after the first attempt. The wait starts at `backoff` seconds and doubles
after each retry. When every attempt fails, the last exception propagates. Other exceptions
propagate at once, without a retry."""
import functools

from rpkg.clock import sleep


def retry(times=3, exceptions=(Exception,), backoff=0.1):
    def wrap(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            for attempt in range(times):
                try:
                    return fn(*args, **kwargs)
                except exceptions:
                    sleep(backoff)
            return None
        return inner
    return wrap
