"""Closed-table classification.

Pure interface: check_not_compiled(mapping) -> Classification(errors, network).
Classification is not enforcement or launch authorization. Implementation review and
the decision about a token budget remain pending. Empty input and accepted rows
test this pure classifier only. No harness or credential resolver is used.
"""
from copy import deepcopy
from importlib import import_module
import json
from pathlib import Path

import pytest

FIXTURE = json.loads((Path(__file__).parent / "data" / "launcher-not-compiled.json").read_text())


def check(fields):
    return import_module("ritma.launcher_conditions").check_not_compiled(fields).errors


def test_empty_restrictions_have_no_unknown_key():
    assert check({}) == []


@pytest.mark.parametrize("value", [None, False, 0, "", [], {}, "required"])
def test_unknown_key_refuses_by_name_even_for_falsey_values(value):
    errors = check({"future_test.restriction": value})
    assert [error.path for error in errors] == ["future_test.restriction"]


def test_all_unknown_keys_are_reported_without_mutating_input():
    fields = {"future_test.second": [], "future_test.first": "required"}
    errors = check(fields)
    assert sorted(error.path for error in errors) == ["future_test.first", "future_test.second"]
    assert fields == {"future_test.second": [], "future_test.first": "required"}


def test_real_target_shape_keeps_token_budget_refused_pending_decision():
    # Producer emits nested model.budget/sandbox.fs, not flattened leaf keys.
    fields = deepcopy(FIXTURE["not_compiled"])
    assert fields["model.budget"] == {"max_tokens": 200000}
    assert fields["sandbox.tier"] == "read_only"  # not_compiled reports the unfulfilled outer boundary.
    errors = check(fields)
    assert [error.path for error in errors] == ["model.budget.max_tokens"]
    assert fields == FIXTURE["not_compiled"]


def test_remaining_draft_rows_classify_without_granting_execution():
    fields = deepcopy(FIXTURE["not_compiled"])
    del fields["model.budget"]
    assert check(fields) == []


@pytest.mark.parametrize("field,value,path", [
    ("sandbox.tier", "full", "sandbox.tier"),
    ("sandbox.fs", {"read": ["."], "write": ["/tmp"]}, "sandbox.fs.write"),
    ("sandbox.fs", {"read": ["/"], "write": []}, "sandbox.fs.read"),
    ("sandbox.fs", {"read": ["."], "write": [], "future": True}, "sandbox.fs.future"),
    ("sandbox.network", "allowlist", "sandbox.network"),
    ("memory.session", "shared", "memory.session"),
    ("memory.long_term", "persistent", "memory.long_term"),
    ("memory.retrieval", "enabled", "memory.retrieval"),
    ("context_policy.compaction", "auto", "context_policy.compaction"),
    ("context_policy.prune", "auto", "context_policy.prune"),
    ("context_policy.future", "none", "context_policy.future"),
    ("planner.mode", "auto", "planner.mode"),
    ("bootstrap.promote", "always", "bootstrap.promote"),
    ("bootstrap.tools", ["read_file"], "bootstrap.tools"),
    ("stop_rule.done", "always", "stop_rule.done"),
    ("hooks[0]", {"on": "pre_tool", "tool": "*", "action": "deny"}, "hooks[0]"),
    ("model.budget", {"max_usd": 1}, "model.budget.max_usd"),
])
def test_unenforced_value_or_new_nested_key_refuses_by_name(field, value, path):
    assert [error.path for error in check({field: value})] == [path]


@pytest.mark.parametrize("budget", [1, 200000])
def test_no_token_budget_is_accepted_before_the_pending_decision(budget):
    assert [e.path for e in check({"model.budget": {"max_tokens": budget}})] == ["model.budget.max_tokens"]


@pytest.mark.parametrize("tier,writes", [("read_only", []), ("workspace_write", ["."])])
def test_draft_supported_tiers_are_classification_only(tier, writes):
    # These rows name the intended boundary. They grant no permission to run it
    # before an enforcing launcher has its own security review approval.
    assert check({"sandbox.tier": tier, "sandbox.fs": {"read": ["."], "write": writes}}) == []


def test_read_only_cannot_accept_a_write_scope():
    errors = check({"sandbox.tier": "read_only", "sandbox.fs": {"read": ["."], "write": ["."]}})
    assert [e.path for e in errors] == ["sandbox.fs.write"]


@pytest.mark.parametrize("fields,path", [
    ({"sandbox.fs": {"write": ["."]}}, "sandbox.fs.write"),
    ({"stop_rule.max_steps": True}, "stop_rule.max_steps"),
    ({"stop_rule.max_steps": 0}, "stop_rule.max_steps"),
    ({"stop_rule.max_steps": 1.0}, "stop_rule.max_steps"),
    ({"evaluator.future": "anything"}, "evaluator.future"),
    ({"tools[0].guidance.extra": "anything"}, "tools[0].guidance.extra"),
    ({"hooks[0]": {"action": "log", "on": "pre_tool", "future": "yes"}}, "hooks[0]"),
    ({"model.budget": {}}, "model.budget"),
    ({"sandbox.fs": []}, "sandbox.fs"),
])
def test_classifier_refuses_ambiguous_and_unknown_shapes(fields, path):
    assert [e.path for e in check(fields)] == [path]


def test_refusal_does_not_echo_value():
    errors = check({"memory.session": "synthetic-private-canary"})
    assert errors and "synthetic-private-canary" not in str(errors)


def test_advisory_twin_and_log_hook():
    assert check({"tools[0].guidance": "read carefully", "model.effort": "medium",
                  "hooks[0]": {"on": "post_tool", "action": "log"}}) == []


def test_open_network_has_explicit_unenforced_marker():
    result = import_module("ritma.launcher_conditions").check_not_compiled({"sandbox.network": "open"})
    assert getattr(result, "network", None) == "unenforced/open"
    assert result.errors == []


@pytest.mark.parametrize("fields", [{}, {"sandbox.network": "none"}, None])
def test_missing_or_refused_network_never_claims_isolation(fields):
    result = import_module("ritma.launcher_conditions").check_not_compiled(fields)
    assert getattr(result, "network", None) == "unclassified"


@pytest.mark.parametrize("steps", [51, 1000000])
def test_max_steps_above_design_limit_refuses_by_name(steps):
    assert [e.path for e in check({"stop_rule.max_steps": steps})] == ["stop_rule.max_steps"]


@pytest.mark.parametrize("steps", [1, 49, 50])
def test_max_steps_within_design_limit_is_accepted(steps):
    assert check({"stop_rule.max_steps": steps}) == []
