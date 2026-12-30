"""An improve proposal may never widen the sandbox (tier, network, approval, fs, hosts).

Each widening is refused by name before any probe; narrowing, or leaving the sandbox as is, is allowed. This
holds for every proposal source, the model proposer's included. No model is called.
"""
import pytest

from ritma import improve
from ritma.loader import load

INPUT = """name: w
base: claude-code
sandbox: {tier: workspace_write, network: allowlist, hosts: [pypi.org], approval: on_request,
          fs: {read: ["."], write: ["src"]}}
"""


def check(patch_text, base_text=INPUT):
    data, _ = load(base_text)
    return improve._check_patch(data, patch_text)


SANDBOX = "sandbox: {{tier: {tier}, network: {network}, hosts: {hosts}, approval: {approval}, fs: {fs}}}\n"
SAME = dict(tier="workspace_write", network="allowlist", hosts="[pypi.org]", approval="on_request",
            fs="{read: ['.'], write: [src]}")


@pytest.mark.parametrize("field,change", [
    ("sandbox.tier", {"tier": "full"}),
    ("sandbox.network", {"network": "open"}),
    ("sandbox.approval", {"approval": "never"}),
    ("sandbox.hosts", {"hosts": "[pypi.org, evil.example]"}),
    ("sandbox.fs", {"fs": "{read: ['.'], write: [src, '/']}"}),
    ("sandbox.fs", {"fs": "{read: ['.']}"}),  # dropping the write scope unscopes writes
])
def test_kn_a_widening_proposal_is_refused_naming_the_field(field, change):
    patch, errors = check(SANDBOX.format(**{**SAME, **change}))
    assert patch is None and any(str(e).startswith(f"{field}: ") and "wider" in str(e) for e in errors), errors


def test_kn_dropping_the_fs_scope_entirely_is_a_widening():
    patch, errors = check("sandbox: {tier: workspace_write, network: allowlist, hosts: [pypi.org], approval: on_request}\n")
    assert patch is None and any(str(e).startswith("sandbox.fs: ") for e in errors)


def test_narrowing_and_the_same_sandbox_are_allowed():
    for change in ({}, {"tier": "read_only"}, {"network": "none"}, {"approval": "always"}, {"hosts": "[]"},
                   {"fs": "{read: ['.'], write: []}"}):
        patch, errors = check(SANDBOX.format(**{**SAME, **change}))
        assert not errors and patch, (change, errors)


def test_a_proposal_that_leaves_the_sandbox_alone_is_unaffected():
    patch, errors = check("prompt: {system: Be careful.}\n")
    assert not errors and patch == {"prompt": {"system": "Be careful."}}


def test_widening_is_judged_against_the_inherited_base_sandbox():
    # The input declares no sandbox, so the claude-code base's (tier full, network open) is what it has.
    patch, errors = check("sandbox: {tier: full, network: open, approval: never}\n", "name: w\nbase: claude-code\n")
    assert patch is None and [str(e).split(":")[0] for e in errors] == ["sandbox.approval"]


def test_the_refused_proposal_is_never_probed():
    result = improve.improve(INPUT, [{"id": "t", "input": "q", "expected": "q"}],
                             [("wide", SANDBOX.format(**{**SAME, "tier": "full"}))], mode="echo-user", judge="exact")
    assert result["proposals"][0]["status"] == "refused" and "sandbox.tier" in result["proposals"][0]["reason"]


# --- posture is wider than the sandbox: tools, MCP servers, hooks and subagent tools may only keep or narrow ---

POSTURE = """name: w
base: claude-code
tools: [{id: read_file}, {id: grep}, {id: edit_file}]
hooks:
  - {on: pre_tool, tool: edit_file, action: ask, reason: Edits need a look.}
  - {on: post_tool, tool: "*", action: log}
subagents:
  - {name: reader, provider: fresh, description: Reads., prompt: Read files., tools: [read_file]}
"""


@pytest.mark.parametrize("field,patch", [
    ("tools", "tools: [{id: read_file}, {id: grep}, {id: edit_file}, {id: bash}]\n"),
    ("tools", "tools: [{id: read_file}, {id: grep}, {id: edit_file}, {id: web_fetch}]\n"),
    ("tools", "tools: [{id: read_file}, {id: grep}, {id: edit_file}, {mcp: github}]\n"),
    ("tools", "tools: [{id: read_file}, {mcp: filesystem}]\n"),
    ("hooks", "hooks: [{on: pre_tool, tool: '*', action: allow}, {on: pre_tool, tool: edit_file, action: ask}]\n"),
    ("hooks", "hooks: [{on: post_tool, tool: '*', action: log}]\n"),  # drops the ask hook
    ("subagents", "subagents: [{name: reader, provider: fresh, description: R., prompt: R., tools: [read_file, edit_file, bash]}]\n"),
    ("subagents", "subagents: [{name: other, provider: external, harness: minimal}]\n"),
])
def test_kn_h1_a_posture_widening_is_refused_naming_the_component(field, patch):
    got, errors = check(patch, POSTURE)
    assert got is None and any(str(e).startswith(f"{field}") and "wider" in str(e) for e in errors), errors


@pytest.mark.parametrize("patch", [
    "tools: [{id: read_file}, {id: grep}]\n",  # drops a tool
    "hooks: [{on: pre_tool, tool: edit_file, action: deny}, {on: post_tool, tool: '*', action: log}]\n",  # ask -> deny
    "hooks: [{on: pre_tool, tool: edit_file, action: ask}, {on: pre_tool, tool: grep, action: deny}]\n",  # adds a deny
    "subagents: []\n",
    "subagents: [{name: reader, provider: fresh, description: R., prompt: Read carefully., tools: [read_file]}]\n",
    "prompt: {system: Be careful.}\n",
])
def test_h1_keeping_or_narrowing_posture_is_allowed(patch):
    got, errors = check(patch, POSTURE)
    assert not errors and got, errors


def test_h1_allow_widen_lets_a_named_component_widen_and_nothing_else():
    data, _ = load(POSTURE)
    patch, errors = improve._check_patch(data, "tools: [{id: read_file}, {id: grep}, {id: edit_file}, {id: bash}]\n",
                                         allow_widen=("tools",))
    assert not errors and patch
    patch, errors = improve._check_patch(data, "sandbox: {tier: full, network: open, approval: never}\n",
                                         allow_widen=("tools",))
    assert patch is None  # claude-code's base is already full/open: approval never widens on_request


def test_h1_a_model_proposal_never_gets_allow_widen():
    rows = improve.improve(POSTURE, [{"id": "t", "input": "q", "expected": "q"}],
                           [("model-r1-1", "tools: [{id: read_file}, {id: grep}, {id: edit_file}, {id: bash}]\n"),
                            ("file.yaml", "tools: [{id: read_file}, {id: grep}, {id: edit_file}, {id: bash}]\n")],
                           mode="echo-user", judge="exact", allow_widen=("tools",), strict_ids={"model-r1-1"})["proposals"]
    status = {r["id"]: r["status"] for r in rows}
    assert status["model-r1-1"] == "refused" and status["file.yaml"] != "refused"
