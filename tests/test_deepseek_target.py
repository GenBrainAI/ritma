"""`ritma build --base deepseek-harness` emits data only.

No install, no execution. The profile patch uses fixed upstream plugin ids and static values only.
Anything the target cannot express is refused by name, or listed under not_compiled (every declared field is one or the other).
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ritma.build import build
from ritma.deepseek_target import COMPILED, PLUGIN_IDS
from ritma.loader import load
from ritma.resolve import resolve

ROOT = Path(__file__).resolve().parent.parent


def ds(extra=""):
    data, errors = load("name: probe\nbase: deepseek-harness\n" + extra)  # Ritma's loader: `on` stays a key
    assert not errors, errors
    return data


def built(extra=""):
    config, errors = build(ds(extra), target="deepseek-harness")
    assert not errors, errors
    return config


def entries(config):
    return {e["id"]: e for e in config["profile_patch"]}


def test_base_builds_with_fixed_ids_and_static_values_only():
    config = built()
    assert config["ritma"] == 1 and config["target"] == "deepseek-harness" and config["name"] == "probe"
    assert {e["id"] for e in config["profile_patch"]} <= PLUGIN_IDS
    text = yaml.safe_dump(config["profile_patch"])
    assert not load("patch: " + json.dumps(config["profile_patch"]))[1]  # the tag-refusing loader accepts it
    assert "!!" not in text and "process." not in text


def test_model_route_maps_to_upstream_default_model():
    assert entries(built())["agent-default-model"]["config"] == {"provider": "deepseek-official", "model": "deepseek-flash"}
    assert entries(built("model: {adapter: deepseek, route: deepseek-pro}\n"))["agent-default-model"]["config"]["model"] == "deepseek-pro"


def test_prompt_maps_to_persona_prefix_with_guardrails():
    prefix = entries(built("prompt: {system: Be brief., guardrails: [No secrets.]}\n"))["system-prompt"]["config"]["personaPrefix"]
    assert prefix.startswith("Be brief.") and "- No secrets." in prefix


def test_file_tools_map_to_per_tool_flags_and_others_are_disabled():
    e = entries(built("tools: [{id: read_file}, {id: grep}, {id: glob}]\n"))
    assert e["tool-fs"]["config"] == {"read": True, "write": False, "edit": False}
    assert not e["tool-fs-search"].get("disabled")
    for off in ("tool-bash", "tool-todo", "tool-web", "tool-skill", "tool-subagent", "tool-workflow", "plugin-manager", "hmr"):
        assert e[off] == {"id": off, "disabled": True}, off


def test_no_tools_disables_every_tool_plugin():
    e = entries(built("tools: []\n"))
    assert e["tool-fs"] == {"id": "tool-fs", "disabled": True} and e["tool-fs-search"]["disabled"] is True


def test_sandbox_tier_maps_and_approval_is_always_fail_closed():
    for tier, mode in (("read_only", "read-only"), ("workspace_write", "workspace-write")):
        for approval in ("never", "on_request", "always"):
            e = entries(built(f"sandbox: {{tier: {tier}, network: open, approval: {approval}}}\n"))
            assert e["sandbox-policy"]["config"] == {"mode": mode}
            assert e["approval"]["config"] == {"policy": "never"}  # upstream never = auto-reject (fail-closed)


def test_credentials_store_and_extension_loading_are_disabled():
    e = entries(built())
    for off in ("credentials", "authorization", "deepseek-account", "tool-plugin-manager"):
        assert e[off]["disabled"] is True


def test_limits_and_not_compiled():
    config = built("stop_rule: {max_steps: 3, max_seconds: 60}\n")
    assert config["limits"] == {"max_seconds": 60}
    assert config["not_compiled"]["stop_rule.max_steps"] == 3  # no upstream step limit; launcher's job
    assert config["not_compiled"]["sandbox.network"] == "open"  # a no-op today; a restriction is refused


@pytest.mark.parametrize("extra,field", [
    ("model: {adapter: anthropic, route: claude-haiku-4-5-20251001}\n", "model.adapter"),
    ("sandbox: {tier: full, network: open, approval: never}\n", "sandbox.tier"),
    ("tools: [{id: grep}]\n", "tools"),
    ("tools: [{id: web_fetch}]\n", "tools"),
    ("tools: [{mcp: github}]\n", "tools"),
    ("hooks: [{on: pre_tool, tool: bash, action: deny}]\n", "hooks[0]"),
])
def test_unexpressible_is_refused_by_name(extra, field):
    config, errors = build(ds(extra), target="deepseek-harness")
    assert config is None and field in [e.path for e in errors]


def test_every_field_is_compiled_or_listed():
    for extra in ("", "tools: [{id: read_file, guidance: Read first.}]\n"):
        full, _ = resolve(yaml.safe_dump(ds(extra)))
        config = built(extra)
        paths = set()
        for c, v in full.items():
            if c in ("name", "description"):
                continue
            if isinstance(v, dict):
                paths |= {f"{c}.{k}" for k in v}
            elif isinstance(v, list):
                paths |= {f"{c}[{i}]" for i in range(len(v))}
        listed = set(config["not_compiled"])
        assert {p for p in paths - listed if not (p.startswith("tools[") or p.startswith("hooks["))} <= COMPILED


def test_cli_builds_and_claude_code_still_refuses_the_base(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text("name: probe\nbase: deepseek-harness\n")
    run = lambda target: subprocess.run([sys.executable, "-m", "ritma", "build", str(path), "--base", target],
                                        cwd=ROOT, capture_output=True, text=True)
    ok = run("deepseek-harness")
    assert ok.returncode == 0 and json.loads(ok.stdout)["target"] == "deepseek-harness"
    refused = run("claude-code")
    assert refused.returncode == 1 and "base" in refused.stderr


# --- values that must not reach the config -------------------------------------------------------

@pytest.mark.parametrize("route", ["!!js process.exit(1)", "${process.env.HOME}", "deepseek flash", "", "a" * 80])
def test_b1_route_must_be_a_model_id(route):
    config, errors = build(ds(f"model: {{adapter: deepseek, route: {json.dumps(route)}}}\n"), target="deepseek-harness")
    assert config is None and "model.route" in [e.path for e in errors]


@pytest.mark.parametrize("system", ["!!js process.exit(1)", "Hello ${process.env.HOME}"])
def test_b1_no_emitted_value_starts_with_a_tag_or_holds_an_interpolation(system):
    config, errors = build(ds(f"prompt: {{system: {json.dumps(system)}}}\n"), target="deepseek-harness")
    assert config is None and "prompt.system" in [e.path for e in errors]


def test_patch_written_the_launchers_way_reads_back_as_the_same_data(tmp_path):
    config = built("prompt: {system: 'Answer: be brief. # not a comment', guardrails: ['Quote \"x\" and use: colons.']}\n")
    path = tmp_path / "patch.yml"
    path.write_text(yaml.safe_dump(config["profile_patch"], sort_keys=False, allow_unicode=True))
    data, errors = load("patch:\n" + "".join("  " + line + "\n" for line in path.read_text().splitlines()))
    assert not errors and data["patch"] == config["profile_patch"]


def test_network_restriction_is_refused_until_enforced():
    for network in ("none", "allowlist"):
        config, errors = build(ds(f"sandbox: {{tier: read_only, network: {network}, approval: never}}\n"), target="deepseek-harness")
        assert config is None and "sandbox.network" in [e.path for e in errors]


@pytest.mark.parametrize("on", ["post_tool", "pre_turn", "post_turn"])
def test_any_deny_or_ask_hook_is_refused(on):
    config, errors = build(ds(f"hooks: [{{on: {on}, action: deny}}]\n"), target="deepseek-harness")
    assert config is None and "hooks[0]" in [e.path for e in errors]


def test_model_authored_code_runtime_is_disabled_by_id():
    e = entries(built())
    for off in ("ptc-runtime", "workflow-ptc", "tool-workflow"):
        assert e[off] == {"id": off, "disabled": True}, off


def test_upstream_defaults_the_patch_leaves_are_named():
    from ritma.deepseek_target import UPSTREAM_DEFAULTS
    upstream = {l.strip() for l in (ROOT / "tests" / "data" / "deepseek-base-plugin-ids.txt").read_text().splitlines()
                if l.strip() and not l.startswith("#")}
    config = built()
    named = {e["id"] for e in config["profile_patch"]}
    assert set(config["upstream_defaults"]) == set(UPSTREAM_DEFAULTS) == upstream - named


# --- more review points ---------------------------------------------------------------------

def test_every_always_off_plugin_is_present_and_disabled():
    """N2: dropping any of these from the patch would silently leave it at upstream's default (on).
    The list is fixed here, not read from _ALWAYS_OFF, so removing an id from the constant fails this test."""
    expected_off = {"ptc-runtime", "workflow-ptc", "tool-workflow", "tool-web", "tool-skill", "tool-subagent",
                    "tool-subagent-fork", "tool-subagent-control", "tool-subagent-list-agents", "tool-goal", "tool-jobs",
                    "tool-pwsh", "tool-plugin-manager", "plugin-manager", "hmr", "credentials", "authorization",
                    "deepseek-account"}
    e = entries(built("tools: [{id: read_file}, {id: write_file}, {id: edit_file}, {id: grep}, {id: glob}, {id: bash}, {id: todo}]\n"))
    for plugin in sorted(expected_off):
        assert e.get(plugin) == {"id": plugin, "disabled": True}, plugin


def test_no_upstream_tool_plugin_is_left_on_by_default_unreviewed():
    """Every upstream `tool-*` plugin is named in the patch (on only when selected, else off), except the
    reviewed list below. A new upstream tool at a new pin fails here until it is classified."""
    upstream = {l.strip() for l in (ROOT / "tests" / "data" / "deepseek-base-plugin-ids.txt").read_text().splitlines()
                if l.strip() and not l.startswith("#")}
    named = {e["id"] for e in built()["profile_patch"]}
    reviewed_defaults = {"tool-working-directory",  # model-facing cwd tool; bounded by sandbox-policy
                         "tool-result-pruner"}  # compaction (dsh-compaction-tool-result-pruner), not a model tool
    assert {p for p in upstream if p.startswith("tool-")} - named == reviewed_defaults


# COMPILED must be honest: changing each claimed field changes the patch or limits, or refuses.
VARIANTS = {
    "model.adapter": "anthropic",
    "model.route": "deepseek-pro",
    "prompt.system": "A different prompt.",
    "prompt.guardrails": ["A different rule."],
    "prompt.max_chars": 5,
    "tools": [{"id": "bash"}],
    "sandbox.tier": "workspace_write",
    "sandbox.approval": "never",  # compiled to the same fail-closed value: checked below as a refusal-free constant
    "stop_rule.max_seconds": 7,
    "hooks": [{"on": "post_tool", "action": "deny"}],
}


def compiled_part(patch):
    config, errors = build(patch, target="deepseek-harness")
    if errors:
        return ("refused", tuple(sorted(e.path for e in errors)))
    return {k: v for k, v in config.items() if k not in ("not_compiled", "upstream_defaults")}


def test_every_compiled_path_changes_the_compiled_config():
    full, _ = resolve("name: probe\nbase: deepseek-harness\n")
    assert set(VARIANTS) == COMPILED, "a COMPILED path needs a variant here, and a variant needs to be COMPILED"
    base = {"name": "probe", "base": "deepseek-harness"}
    before = compiled_part(base)
    for path, value in VARIANTS.items():
        component, _, key = path.partition(".")
        patch = {**base, component: {**full[component], key: value} if key else value}
        if path == "sandbox.approval":
            # Every approval value compiles to upstream `never` (fail-closed): the field IS compiled, to a constant.
            assert compiled_part(patch) == before and entries(built())["approval"]["config"] == {"policy": "never"}
            continue
        assert compiled_part(patch) != before, f"{path} is declared COMPILED but changing it changes nothing"


# --- the last review points ------------------------------------

def test_upstream_never_means_auto_reject_read_from_the_pinned_source():
    """Owed source fact: upstream `never` = every approval ask resolves `rejected` (fail-closed), the
    OPPOSITE of Codex's `never`. tests/data holds the verbatim lines from the verified archive at the pin."""
    text = (ROOT / "tests" / "data" / "upstream-approval-never.txt").read_text()
    assert "`'never'` — never prompt anyone: every ask resolves `'rejected'`" in text
    assert "if (this.effectivePolicy(session) === 'never') return 'rejected'" in text
    assert entries(built())["approval"]["config"] == {"policy": "never"}


# Launcher condition 2: each listed default is either disabled, on only with its tool, or kept on
# with an upstream reason. Disabled is the default.
CONDITION_2 = {
    "remote-access": "on", "typert-loader": "on",
    "subprocess": "with-bash", "shell-env": "with-bash",
    "web": "off", "web-fetch-http": "off", "web-search-deepseek": "off", "mcp-resources": "off",
    "subagent-spawn-in-process": "off", "skill-filesystem": "off",
}


def test_condition_2_reachable_defaults():
    from ritma.deepseek_target import REVIEWED_ON
    without, with_bash = entries(built("tools: []\n")), entries(built("tools: [{id: bash}]\n"))
    for plugin, rule in CONDITION_2.items():
        if rule == "off":
            assert without[plugin] == with_bash[plugin] == {"id": plugin, "disabled": True}, plugin
        elif rule == "with-bash":
            assert without[plugin] == {"id": plugin, "disabled": True} and with_bash[plugin] == {"id": plugin}, plugin
        else:
            assert plugin not in without and plugin not in with_bash, plugin  # left at upstream's default (on)
            assert "cordis.patch.yml:" in REVIEWED_ON[plugin] or "README.md" in REVIEWED_ON[plugin], plugin


@pytest.mark.parametrize("system", ["!js process.exit(1)", "!<tag:yaml.org,2002:js> x", "Hi {{model}}"])
def test_leading_bang_and_persona_templates_are_refused(system):
    config, errors = build(ds(f"prompt: {{system: {json.dumps(system)}}}\n"), target="deepseek-harness")
    assert config is None and "prompt.system" in [e.path for e in errors]


# Reported-but-uncompiled values must remain data-only too.
@pytest.mark.parametrize('value', ['!js forbidden', '  !!js forbidden', 'prefix ${forbidden}', 'prefix {{forbidden}}'])
@pytest.mark.parametrize('field', ['tools[0].guidance', 'sandbox.fs'])
def test_not_compiled_unsafe_value_is_refused_by_field(value, field):
    full, errors = resolve('name: probe\nbase: deepseek-harness\n')
    assert not errors
    full['base'] = 'deepseek-harness'
    if field == 'tools[0].guidance':
        full['tools'] = [{'id': 'read_file', 'guidance': value}]
    else:
        full['sandbox']['fs']['read'] = [value]
    config, errors = build(full, target='deepseek-harness')
    assert config is None
    assert field in [error.path for error in errors]
    assert all(value not in error.message for error in errors)


def test_not_compiled_safe_values_are_preserved():
    full, errors = resolve('name: probe\nbase: deepseek-harness\n')
    assert not errors
    full['base'] = 'deepseek-harness'
    full['tools'] = [{'id': 'read_file', 'guidance': 'Read first! Use {ordinary} text.'}]
    full['sandbox']['fs']['read'] = ['.', '/tmp/ordinary']
    config, errors = build(full, target='deepseek-harness')
    assert not errors
    assert config['not_compiled']['tools[0].guidance'] == full['tools'][0]['guidance']
    assert config['not_compiled']['sandbox.fs']['read'] == full['sandbox']['fs']['read']


def test_cli_not_compiled_refusal_emits_no_config(tmp_path):
    path = tmp_path / 'unsafe-guidance.yaml'
    path.write_text(yaml.safe_dump({'name': 'probe', 'base': 'deepseek-harness',
                                   'tools': [{'id': 'read_file', 'guidance': '${canary_not_echoed}'}]}))
    result = subprocess.run([sys.executable, '-m', 'ritma', 'build', str(path),
                             '--base', 'deepseek-harness'], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 1
    assert result.stdout == ''
    assert 'tools[0].guidance' in result.stderr
    assert 'canary_not_echoed' not in result.stderr
