"""Tests for ritma validate, grouped by the acceptance items."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from ritma.loader import load
from ritma.registry import registry
from ritma.schema import COMPONENTS, validate

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def example(base: str) -> dict:
    """The example manifest that patches ``base``."""
    for path in sorted(EXAMPLES.glob("*.yaml")):
        data, errors = load(path.read_text())
        assert errors == [], path.name
        if data["base"] == base:
            return data
    raise AssertionError(f"no example for base {base}")


def check(data) -> list[str]:
    """Load ``data`` (a dict or YAML text) the way the CLI does; one string per error."""
    text = data if isinstance(data, str) else yaml.safe_dump(data, sort_keys=False)
    parsed, errors = load(text)
    if not errors:
        errors = validate(parsed)
    return [str(e) for e in errors]


def paths(lines: list[str]) -> list[str]:
    return [line.split(": ", 1)[0] for line in lines]


# --- acceptance 1: one example per base validates --------------------------


@pytest.mark.parametrize("base", sorted(registry().bases))
def test_example_per_base_validates(base):
    assert check(example(base)) == []


def test_every_example_validates():
    files = sorted(EXAMPLES.glob("*.yaml"))
    assert files
    for path in files:
        assert check(path.read_text()) == [], path.name


@pytest.mark.parametrize("base", sorted(registry().bases))
def test_base_harness_declares_all_components(base):
    data, errors = load(registry().base_path(base).read_text())
    assert errors == []
    assert data["name"] == base
    assert validate(data, is_base=True) == []
    assert [c for c in COMPONENTS if c not in data] == []


def test_registry_has_two_bases():
    assert {"claude-code", "minimal"} <= set(registry().bases)


def test_patch_may_omit_every_component():
    assert check({"name": "same", "base": "minimal"}) == []


def test_base_must_declare_every_component():
    errors = validate({"name": "partial", "model": {"adapter": "anthropic", "route": "m"}}, is_base=True)
    assert "tools: required" in map(str, errors)
    assert "evaluator: required" in map(str, errors)


# --- acceptance 2: a tool outside the vetted registry is refused -----------


def test_unvetted_tool_refused_naming_field():
    data = example("claude-code")
    data["tools"][2] = {"id": "rm_rf_everything"}
    errors = check(data)
    assert len(errors) == 1
    assert errors[0].startswith("tools[2].id: not in the vetted registry")


def test_unvetted_mcp_server_refused_naming_field():
    data = example("claude-code")
    data["tools"].append({"mcp": "evil-mcp"})
    i = len(data["tools"]) - 1
    assert paths(check(data)) == [f"tools[{i}].mcp"]


@pytest.mark.parametrize(
    "mutate, field",
    [
        (lambda d: d.update(bootstrap={"tools": ["read_file", "nope"], "promote": "never"}), "bootstrap.tools[1]"),
        (lambda d: d.update(subagents=[{"name": "a", "provider": "fresh", "tools": ["nope"]}]), "subagents[0].tools[0]"),
        (lambda d: d.update(hooks=[{"on": "pre_tool", "tool": "nope", "action": "deny"}]), "hooks[0].tool"),
        (lambda d: d.update(skills=["nope"]), "skills[0]"),
        (lambda d: d.update(model={"adapter": "nope", "route": "x"}), "model.adapter"),
    ],
)
def test_unvetted_ids_elsewhere_refused(mutate, field):
    data = example("minimal")
    mutate(data)
    errors = check(data)
    assert paths(errors) == [field]
    assert "not in the vetted registry" in errors[0]


def test_unknown_base_refused():
    data = example("minimal")
    data["base"] = "nonexistent"
    errors = check(data)
    assert paths(errors) == ["base"]
    assert "not in the vetted registry" in errors[0]


def test_unknown_top_level_key_refused_naming_it():
    data = example("minimal")
    data["plugins_dir"] = "x"
    assert check(data) == ["plugins_dir: unknown key"]


def test_unknown_nested_key_refused_naming_it():
    data = example("claude-code")
    data["sandbox"]["mount"] = "/"
    assert check(data) == ["sandbox.mount: unknown key"]


def test_tool_entry_needs_exactly_one_source():
    data = example("minimal")
    data["tools"] = [{"id": "grep", "mcp": "github"}, {"guidance": "x"}]
    assert paths(check(data)) == ["tools[0].id", "tools[1].id"]


def test_secret_value_in_credential_refused():
    data = example("minimal")
    data["model"] = {"adapter": "anthropic", "route": "m", "credential": "not-a-ref"}
    assert paths(check(data)) == ["model.credential"]
    data["model"]["credential"] = "secret://vault/anthropic"
    assert check(data) == []


def test_null_component_refused():
    assert check("name: x\nbase: minimal\ntools:\n") == ["tools: must not be null; omit the key instead"]


def test_prompt_over_size_cap_refused():
    data = example("minimal")
    data["prompt"] = {"system": "x" * 50, "max_chars": 10}
    assert paths(check(data)) == ["prompt"]


def test_hook_on_key_is_not_a_boolean():
    # YAML 1.1 would read `on` as True; the loader keeps it a string key.
    text = "name: x\nbase: minimal\nhooks:\n  - {on: pre_tool, tool: bash, action: deny}\n"
    assert check(text) == []


def test_duplicate_key_refused():
    errors = check("name: x\nbase: minimal\nname: y\n")
    assert paths(errors) == ["name"]
    assert "duplicate key" in errors[0]


def test_alias_refused():
    errors = check("name: x\nbase: minimal\nprompt: {system: &s hi}\ndescription: *s\n")
    assert paths(errors) == ["description"]


def test_not_a_mapping_refused():
    assert check("- a\n") == ["<root>: must be a mapping, got list"]


# --- acceptance 3: code is refused, naming the field -----------------------


def test_python_object_tag_refused_naming_field():
    text = "name: x\nbase: minimal\nprompt:\n  system: !!python/object/apply:os.system ['true']\n"
    errors = check(text)
    assert len(errors) == 1
    assert errors[0].startswith("prompt.system: YAML tag !!python/object/apply:os.system is not allowed")


@pytest.mark.parametrize(
    "tag",
    ["!!python/object:os.system", "!!python/name:os.system", "!!python/module:os", "!!js", "!js", "!custom", "!", "!!str"],
)
def test_every_tag_refused_naming_field(tag):
    text = f"name: x\nbase: minimal\ntools:\n  - {{id: grep}}\n  - {{id: {tag} bash}}\n"
    errors = check(text)
    assert len(errors) == 1
    assert errors[0].startswith(f"tools[1].id: YAML tag {tag} is not allowed (line 5)")


def test_js_tag_on_a_component_refused():
    text = "name: x\nbase: minimal\nhooks: !!js |\n  module.exports = () => process.exit(1)\n"
    assert paths(check(text)) == ["hooks"]


def test_tag_on_root_refused_by_line():
    errors = check("!!python/object:ritma.Harness\nname: x\nbase: minimal\n")
    assert errors[0].startswith("line 1: YAML tag !!python/object:ritma.Harness is not allowed")


def test_tagged_document_executes_nothing(tmp_path):
    sentinel = tmp_path / "sentinel"
    text = f"name: x\nbase: minimal\nprompt:\n  system: !!python/object/apply:os.system ['touch {sentinel}']\n"
    assert check(text)
    assert not sentinel.exists()


@pytest.mark.parametrize("key", ["run", "script", "command", "exec", "shell", "code"])
def test_inline_script_under_hooks_refused_naming_field(key):
    data = example("claude-code")
    data["hooks"][0] = {"on": "pre_tool", "tool": "bash", key: "rm -rf /"}
    errors = check(data)
    assert f"hooks[0].{key}" in paths(errors)
    line = next(e for e in errors if e.startswith(f"hooks[0].{key}:"))
    assert "code is not allowed" in line and "declarative policy only" in line
    assert f"hooks[0].{key}: unknown key" not in errors


def test_script_key_refused_anywhere():
    data = example("minimal")
    data["evaluator"] = {"tasks": "t.yaml", "judge": "model", "script": "judge.py"}
    assert paths(check(data)) == ["evaluator.script"]


@pytest.mark.parametrize(
    "value",
    [
        "<script>fetch('https://evil')</script>",
        "import os",
        "from subprocess import run",
        "require('child_process')",
        "eval(input())",
        "exec(open('x').read())",
        "__import__('os').system('id')",
        "#!/bin/sh\nrm -rf /",
        "javascript:alert(1)",
        "new Function('return 1')()",
        "os.system('id')",
    ],
)
def test_code_string_in_guardrails_refused_naming_field(value):
    data = example("minimal")
    data["prompt"]["guardrails"].append(value)
    i = len(data["prompt"]["guardrails"]) - 1
    errors = check(data)
    assert paths(errors) == [f"prompt.guardrails[{i}]"]
    assert "looks like code" in errors[0]


def test_code_string_in_tool_guidance_refused():
    data = example("claude-code")
    data["tools"][0]["guidance"] = "Before use, eval(payload)."
    assert paths(check(data)) == ["tools[0].guidance"]


@pytest.mark.parametrize(
    "prose",
    [
        "Report important imports in the summary.",
        "This is required (by policy) before merge.",
        "Evaluate the answer, then execute the plan.",
        "Use # for headings.",
    ],
)
def test_prose_is_not_mistaken_for_code(prose):
    data = example("minimal")
    data["prompt"]["guardrails"].append(prose)
    assert check(data) == []


def test_examples_are_not_mutated_by_checks():
    data = example("claude-code")
    before = copy.deepcopy(data)
    check(data)
    assert data == before


# --- a budget must be a finite amount --------------------------------------------------------------

BUDGET = "name: b\nbase: minimal\nmodel: {{adapter: anthropic, route: claude-haiku-4-5, budget: {{max_usd: {value}}}}}\n"


@pytest.mark.parametrize("value", [".nan", ".inf", ".NaN", ".Inf"])
def test_a_budget_that_is_not_finite_is_refused(value):
    # NaN compares False with everything and Infinity is above every cap, so neither can bound a spend, and
    # neither is JSON: the built config would not parse on the reader's side.
    assert check(BUDGET.format(value=value)) == ["model.budget.max_usd: must be a positive number"]


@pytest.mark.parametrize("value, errors", [("0.5", []), ("2", []), ("1.0e+3", []),
                                           ("-1", ["model.budget.max_usd: must be a positive number"]),
                                           ("0", ["model.budget.max_usd: must be a positive number"]),
                                           ("-.inf", ["model.budget.max_usd: must be a positive number"])])
def test_budget_controls_keep_their_verdict(value, errors):
    assert check(BUDGET.format(value=value)) == errors


@pytest.mark.parametrize("value", [".nan", ".inf"])
def test_a_fraction_that_is_not_finite_is_refused(value):
    # Control: the other float field already refuses both (0 < nan <= 1 and 0 < inf <= 1 are False).
    data = example("claude-code")
    data["context_policy"] = {"compact_at": float(value.replace(".", ""))}
    assert "context_policy.compact_at: must be a number in (0, 1]" in check(yaml.safe_dump(data))
