"""The claude-code run config names every manifest field it does not compile.

A field the target cannot honour (sandbox fs/network, memory, ...) used to vanish from the config
with no signal. Now each one is listed under `not_compiled` with its value, so a consumer such as
APU can refuse or enforce it. Nothing is dropped silently: every field is either compiled or listed.
"""
import yaml

from ritma.build import COMPILED, COMPILED_VALUES, build, unrestricting
from ritma.resolve import resolve


def built(text):
    config, errors = build(yaml.safe_load(text))
    assert not errors, errors
    return config


def leaves(full):
    """Every field of a full manifest: component.field for mappings, component[i] for list items."""
    paths = set()
    for component, value in full.items():
        if component in ("name", "description"):  # metadata, not runtime
            continue
        if isinstance(value, dict):
            paths |= {f"{component}.{key}" for key in value}
        elif isinstance(value, list):
            paths |= {f"{component}[{i}]" for i in range(len(value))}  # an empty list declares nothing
        else:
            paths.add(component)
    return paths


def test_unrestricting_sandbox_values_are_listed_too():
    # For the consumer's gate: tier full and network open restrict nothing, and are still reported.
    config = built("name: probe\nbase: claude-code\n")
    assert config["not_compiled"]["sandbox.tier"] == "full" and config["not_compiled"]["sandbox.network"] == "open"
    assert all(unrestricting(k, v) for k, v in config["not_compiled"].items() if k.startswith("sandbox."))


def test_read_only_sandbox_is_listed_not_dropped():
    config = built("name: probe\nbase: minimal\nsandbox: {tier: read_only, network: none, approval: never}\n")
    assert config["not_compiled"]["sandbox.tier"] == "read_only"
    assert config["not_compiled"]["sandbox.network"] == "none"


def test_compiled_fields_are_never_listed():
    config = built("name: probe\nbase: claude-code\n")
    for path in ("model.route", "prompt.system", "sandbox.approval", "stop_rule.max_steps", "tools[0]"):
        assert path not in config["not_compiled"], path


def test_post_tool_hook_is_listed_and_pre_tool_ask_is_not():
    config = built("name: probe\nbase: claude-code\n")
    assert config["not_compiled"]["hooks[1]"] == {"on": "post_tool", "tool": "*", "action": "log"}
    assert "hooks[0]" not in config["not_compiled"]


def test_every_field_is_compiled_or_listed():
    for base in ("claude-code", "minimal"):
        text = f"name: probe\nbase: {base}\n"
        full, errors = resolve(text)
        assert not errors
        config = built(text)
        assert leaves(full) - set(config["not_compiled"]) <= COMPILED | {
            f"{c}[{i}]" for c in ("tools", "hooks", "subagents") for i in range(20)}, base
        listed = set(config["not_compiled"]) & COMPILED
        assert listed <= set(COMPILED_VALUES), base  # only a value-conditional path is ever both
        assert all(config["not_compiled"][p] not in COMPILED_VALUES[p] for p in listed), base


# COMPILED must be honest. For each path it claims, changing that
# field's value must change the compiled config (or make the build refuse). Without this, declaring
# memory.* compiled kept every test green: the very silent drop this file exists to prevent.
VARIANTS = {
    "model.adapter": "openai-compatible",  # refused: claude-code builds only anthropic
    "model.route": "claude-haiku-4-5-20251001",
    "model.budget": {"max_usd": 1.5},
    "model.effort": "low",
    "prompt.system": "A different system prompt.",
    "prompt.guardrails": ["A different rule."],
    "prompt.max_chars": 10,  # refused: the prompt no longer fits
    "tools": [{"id": "read_file"}],
    "sandbox.approval": "always",
    "stop_rule.max_steps": 7,
    "stop_rule.max_seconds": 9,
    "hooks": [{"on": "pre_tool", "tool": "read_file", "action": "deny"}],
    "planner.mode": "plan_mode",
    "subagents": [],
}


def compiled_part(patch):
    config, errors = build(patch)
    if errors:
        return ("refused", tuple(sorted(e.path for e in errors)))
    return {k: v for k, v in config.items() if k != "not_compiled"}


def test_every_compiled_path_changes_the_config():
    base = {"name": "probe", "base": "claude-code"}
    full, _ = resolve("name: probe\nbase: claude-code\n")
    assert set(VARIANTS) == COMPILED, "a COMPILED path needs a variant here, and a variant needs to be COMPILED"
    before = compiled_part(base)
    for path, value in VARIANTS.items():
        component, _, key = path.partition(".")
        patch = {**base, component: {**full[component], key: value} if key else value}
        assert compiled_part(patch) != before, f"{path} is declared COMPILED but changing it changes nothing"
