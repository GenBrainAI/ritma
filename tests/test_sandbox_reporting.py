"""Every target reports its sandbox for the consumer's fail-closed gate."""
import pytest

from ritma.build import build


@pytest.mark.parametrize("target,base", [("claude-code", "minimal"),
                                         ("deepseek-harness", "deepseek-harness")])
def test_every_target_reports_sandbox_tier(target, base):
    manifest = {"name": "report-probe", "base": base,
                "sandbox": {"tier": "read_only", "network": "open", "approval": "always",
                            "fs": {"read": ["."], "write": []}}}
    config, errors = build(manifest, target=target)
    assert errors == []
    assert config["not_compiled"]["sandbox.tier"] == "read_only"
    assert config["not_compiled"]["sandbox.fs"] == {"read": ["."], "write": []}
    # Every sandbox field is reported with its value, network open too, so the gate never reads an absence.
    assert config["not_compiled"]["sandbox.network"] == "open"
