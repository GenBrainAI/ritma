from cfg.defaults import DEFAULTS
from cfg.merge import deep_merge


def load(overrides=None):
    return deep_merge(DEFAULTS, overrides or {})
