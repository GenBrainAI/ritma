"""retry(times, exceptions, backoff): call the function; on one of `exceptions`, wait and call again,
up to `times` retries after the first attempt. The wait starts at `backoff` seconds and doubles
after each retry. When every attempt fails, the last exception propagates. Other exceptions
propagate at once, without a retry."""
import functools

from rpkg import clock


def retry(times=3, exceptions=(Exception,), backoff=0.1):
    def wrap(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            delay = backoff
            for attempt in range(times + 1):
                try:
                    return fn(*args, **kwargs)
                except exceptions:
                    if attempt == times:
                        raise
                    clock.sleep(delay)
                    delay *= 2
        return inner
    return wrap
