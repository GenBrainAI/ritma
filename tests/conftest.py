import pytest


@pytest.fixture(autouse=True)
def _pass_fake_cli_variables(monkeypatch):
    # The fake CLIs are steered by FAKE_* variables; a real run's environment is an allowlist.
    monkeypatch.setenv("RITMA_PASS_ENV", "FAKE_*")
