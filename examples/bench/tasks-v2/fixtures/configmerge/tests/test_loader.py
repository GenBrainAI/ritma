from cfg import load
from cfg.defaults import DEFAULTS


def test_override_then_defaults_again():
    first = load({"server": {"port": 9000, "tls": {"enabled": True}}})
    assert first["server"]["port"] == 9000 and first["server"]["tls"]["enabled"] is True
    again = load()
    assert again["server"]["port"] == 8080 and again["server"]["tls"]["enabled"] is False


def test_lists_are_replaced():
    assert load({"log": {"targets": ["file"]}})["log"]["targets"] == ["file"]
    assert load()["log"]["targets"] == ["stderr"]


def test_defaults_are_never_changed():
    load({"server": {"host": "0.0.0.0"}, "log": {"targets": ["x"]}})
    assert DEFAULTS["server"]["host"] == "127.0.0.1" and DEFAULTS["log"]["targets"] == ["stderr"]


def test_result_does_not_alias_defaults():
    cfg = load()
    cfg["server"]["tls"]["ciphers"].append("rc4")
    assert load()["server"]["tls"]["ciphers"] == ["aes"]
