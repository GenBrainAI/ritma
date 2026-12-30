"""Each base restricts the sandbox only where its target enforces it.

Every build reports every sandbox field it does not compile, with its value, so a consumer's fail-closed gate
(APU's ritma_not_compiled_gate) never has to read an absence. A base on a target that cannot enforce a
restriction declares none: each sandbox entry it leaves under not_compiled must be unrestricting (tier full,
network open), and it declares no fs and no hosts. A user patch may still declare limits; they are listed,
and the gate refuses them.
"""
import pytest
import yaml

from ritma.build import TARGET_BASES, build, unrestricting
from ritma.registry import registry

# deepseek-harness is the one exception, named here: by design its target lists its sandbox for its own
# launcher to enforce (the upstream sandbox-policy mode does not hold the OS boundary). Resolve-only.
EXEMPT = {("deepseek-harness", "deepseek-harness")}


def listed_sandbox(manifest: dict, target: str) -> dict:
    config, errors = build(manifest, target)
    assert not errors, [str(e) for e in errors]
    return {k: v for k, v in config["not_compiled"].items() if k.startswith("sandbox.")}


def restricting(manifest: dict, target: str) -> set[str]:
    return {k for k, v in listed_sandbox(manifest, target).items() if not unrestricting(k, v)}


PAIRS = [(target, base) for target, bases in TARGET_BASES.items() for base in bases]


def test_every_registered_base_has_a_target():
    assert {base for _, base in PAIRS} == set(registry().bases)


@pytest.mark.parametrize("target,base", [p for p in PAIRS if p not in EXEMPT])
def test_every_base_leaves_only_unrestricting_sandbox_entries(target, base):
    assert restricting({"name": "probe", "base": base}, target) == set()


@pytest.mark.parametrize("base", TARGET_BASES["claude-code"])
def test_claude_code_still_reports_tier_and_network_for_the_gate(base):
    assert listed_sandbox({"name": "probe", "base": base}, "claude-code") == {"sandbox.tier": "full", "sandbox.network": "open"}


def test_cursor_still_reports_its_network():
    assert listed_sandbox({"name": "probe", "base": "cursor"}, "cursor") == {"sandbox.network": "open"}


def test_codex_compiles_its_tier_and_network():
    assert listed_sandbox({"name": "probe", "base": "codex"}, "codex") == {}


@pytest.mark.parametrize("network", ["none", "allowlist"])
def test_known_negative_a_claude_code_base_declaring_a_network_limit_fails(network):
    base = yaml.safe_load(registry().base_path("claude-code").read_text())
    patch = {"name": "probe", "base": "claude-code", "sandbox": {**base["sandbox"], "network": network}}
    assert restricting(patch, "claude-code") == {"sandbox.network"}


def test_known_negative_the_old_claude_code_sandbox_fails_on_every_field():
    old = {"tier": "workspace_write", "fs": {"read": ["."], "write": ["."]}, "network": "allowlist",
           "hosts": ["github.com", "pypi.org"], "approval": "on_request"}
    assert restricting({"name": "probe", "base": "claude-code", "sandbox": old}, "claude-code") == {
        "sandbox.tier", "sandbox.fs", "sandbox.network", "sandbox.hosts"}


def test_a_restricting_patch_is_still_listed_on_codex_and_cursor():
    fs = {"tier": "workspace_write", "network": "none", "approval": "never", "fs": {"write": ["."]}}
    assert restricting({"name": "p", "base": "codex", "sandbox": fs}, "codex") == {"sandbox.fs"}
    assert restricting({"name": "p", "base": "cursor", "sandbox": fs}, "cursor") == {"sandbox.fs", "sandbox.network"}


def test_unrestricting_is_only_full_and_open():
    assert unrestricting("sandbox.tier", "full") and unrestricting("sandbox.network", "open")
    assert not unrestricting("sandbox.tier", "read_only") and not unrestricting("sandbox.network", "none")
    assert not unrestricting("sandbox.fs", {}) and not unrestricting("sandbox.hosts", [])
