"""An MCP server runs its own I/O outside the CLI's sandbox, so on codex and cursor it is refused with
sandbox.tier read_only or sandbox.network none, naming tools[i].mcp, unless the registry marks the server
read_only_local (read-only and local). No registered server is marked today. No model is called.
"""
import dataclasses

import pytest

from ritma import registry as registry_module
from ritma.build import build
from ritma.loader import load

READ = "{id: read_file}, {id: list_dir}, {id: grep}, {id: glob}"


def errors_of(text, target):
    config, errors = build(load(text)[0], target)
    return [str(e) for e in errors]


@pytest.mark.parametrize("target,tools,sandbox", [
    ("codex", "{id: read_file}, {id: bash}, {mcp: github}", "{tier: read_only, network: none, approval: never}"),
    ("codex", "{id: write_file}, {id: bash}, {mcp: filesystem}", "{tier: workspace_write, network: none, approval: never}"),
    ("cursor", READ + ", {mcp: github}", "{tier: read_only, network: none, approval: never}"),
    ("cursor", READ + ", {id: write_file}, {id: edit_file}, {id: bash}, {mcp: filesystem}",
     "{tier: workspace_write, network: none, approval: never}"),
])
def test_kn_mcp_with_read_only_or_no_network_is_refused_naming_the_tool(target, tools, sandbox):
    errors = errors_of(f"name: m\nbase: {target}\ntools: [{tools}]\nsandbox: {sandbox}\n", target)
    assert any(e.startswith("tools[") and ".mcp: " in e and "outside the sandbox" in e for e in errors), errors


@pytest.mark.parametrize("target,tools", [
    ("codex", "{id: write_file}, {id: bash}, {mcp: github}"),
    ("cursor", READ + ", {id: write_file}, {id: edit_file}, {id: bash}, {mcp: github}"),
])
def test_mcp_with_a_writable_open_sandbox_still_builds(target, tools):
    text = f"name: m\nbase: {target}\ntools: [{tools}]\nsandbox: {{tier: workspace_write, network: open, approval: never}}\n"
    assert errors_of(text, target) == []


def test_a_server_marked_read_only_local_is_allowed(monkeypatch):
    reg = registry_module.registry()
    marked = dataclasses.replace(reg, mcp_read_only_local=frozenset({"filesystem"}))
    monkeypatch.setattr("ritma.codex_target.registry", lambda: marked)
    text = "name: m\nbase: codex\ntools: [{id: read_file}, {id: bash}, {mcp: filesystem}]\nsandbox: {tier: read_only, network: none, approval: never}\n"
    assert errors_of(text, "codex") == []


def test_no_registered_server_is_marked_read_only_local():
    assert registry_module.registry().mcp_read_only_local == frozenset()


@pytest.mark.parametrize("target,tools", [
    ("codex", "{id: write_file}, {id: bash}, {mcp: github}"),
    ("cursor", READ + ", {id: write_file}, {id: edit_file}, {id: bash}, {mcp: github}"),
])
def test_kn_mcp_with_an_allowlist_network_is_refused_like_none(target, tools):
    text = (f"name: m\nbase: {target}\ntools: [{tools}]\n"
            "sandbox: {tier: workspace_write, network: allowlist, hosts: [pypi.org], approval: never}\n")
    assert any(e.startswith("tools[") and "network allowlist" in e for e in errors_of(text, target))
