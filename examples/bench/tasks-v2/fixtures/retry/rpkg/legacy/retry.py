"""Deprecated: the pre-1.0 retry helper, kept so old `from rpkg.legacy.retry import retry` imports load.
Nothing in rpkg uses it; see rpkg.retrying."""
import time


def retry(times=3):
    def wrap(fn):
        def inner(*args, **kwargs):
            for _ in range(times):
                try:
                    return fn(*args, **kwargs)
                except Exception:
                    time.sleep(1)
        return inner
    return wrap
