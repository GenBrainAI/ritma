# The `codex` build target

`ritma build --base codex` compiles a manifest on the `codex` base into a run config for OpenAI's Codex
CLI (`codex exec`). `ritma bench --target codex` runs it. The principle is the same as for claude-code:
the config is data only, a value Codex cannot express is refused by field, and everything declared but
not enforced is listed under `not_compiled` with its value.

Checked against **Codex CLI 0.160.0** (`codex --version`), logged in with ChatGPT, on 2026-11-05.

## How it was checked

- **Flags.** From `codex exec --help` of 0.160.0.
- **config.toml keys.** Each key was written to a `config.toml` in an empty `CODEX_HOME` and run with
  `codex exec --strict-config`. An unknown key is an error before any model call; a known key reaches the
  model request, which fails with 401 because that home has no login. Rejected this way: `max_turns`,
  `include_apply_patch_tool`, `features.apply_patch`, `tools.apply_patch`, `tools.shell`, `tools.view_image`
  and `approval_policy = "untrusted"` ("no longer supported").
- **Prompt.** `codex debug prompt-input` renders the model-visible input without calling a model.
  `developer_instructions` arrives as the first developer message, byte for byte, with quotes, newlines,
  tabs, backslashes and non-ASCII text, and so does a prompt after `--` that starts with `-`.
- **Tools.** Codex 0.160 runs these models in code mode (the model catalog shows `tool_mode: code_mode_only`
  and `shell_type: unified_exec`). The model sees `exec`, `wait` and `request_user_input`, and calls the
  real tools from inside `exec`. The tool list is not in `prompt-input`, so five small `codex exec` calls on
  gpt-5.6-luna (low effort) asked the model to list them:
  - by default: `apply_patch`, `create_goal`, `exec_command`, `get_goal`, `list_mcp_resource_templates`,
    `list_mcp_resources`, `read_mcp_resource`, `update_goal`, `view_image`, `write_stdin`,
    `image_gen__imagegen`, `web__run` (with `web_search = "live"`);
  - with `web_search = "disabled"` and the `disabled_features` below, plus `--disable shell_tool --disable
    unified_exec`: only `exec_command` and `apply_patch`;
  - with those features off, the model still ran `echo RITMA_OK_$((6*7))` and reported `RITMA_OK_42`.
    **The shell and apply_patch cannot be turned off in 0.160.** No plan tool (`update_plan`) is offered.
  The tool lists are the model's own report, not a schema dump. The shell result is behavioural.

- **MCP.** One real session (2026-11-05, gpt-5.6-luna, low): a manifest with `{mcp: filesystem}`, built by
  `ritma build --base codex` and run with `ritma.runtimes.codex_argv` in a temp directory holding
  `ritma-mcp-marker.txt`. Its `--json` log has
  `{"type":"item.completed","item":{"type":"mcp_tool_call","server":"filesystem","tool":"list_directory","arguments":{"path":"."},"result":{"content":[{"type":"text","text":"[FILE] ritma-mcp-marker.txt"}],...},"status":"completed"}}`
  (55,792 input tokens, 235 output).

## Mapping

| manifest field | run config key | `codex exec` | status |
|---|---|---|---|
| `model.adapter` | (refusal) | only `openai` builds | Ritma rule |
| `model.route` | `model` | `-m` | verified (flag) |
| `model.effort` | `config.model_reasoning_effort` | `-c model_reasoning_effort=` | key verified; values from the model catalog (low, medium, high, xhigh, max). `--strict-config` does not check the value |
| `prompt.system` + `prompt.guardrails` | `system_prompt` | `-c developer_instructions=` | verified (prompt-input). Added after Codex's base instructions; it does not replace them as `claude --system-prompt` does |
| `tools[].id` | `tools` (the Codex tools on) | registry `codex` names | verified by probe (see Tools) |
| `bash` | `exec_command`, `write_stdin` | always on | **required**: a session without it is refused at `tools` or at the deny hook |
| `write_file`, `edit_file` | `apply_patch` | always on | **required** unless `sandbox.tier: read_only`; otherwise refused |
| `read_file`, `list_dir`, `grep`, `glob` | `exec_command` | through the shell | verified: Codex has no dedicated reading tool |
| `web_fetch` | `web_search` | `-c web_search="live"` | key verified, and `web__run` appeared. Only with `sandbox.network: open`; otherwise `disabled` and the tool is listed. Search and open-page, not a plain fetch |
| `todo` | — | — | listed: Codex 0.160 offers no plan tool |
| `tools[].mcp` | `mcp_servers` | `-c mcp_servers.<id>.url=` / `.command=` / `.args=` | verified: stdio `filesystem` in a real session (below); the `url` form (github) only with `--strict-config` |
| `sandbox.tier` | `sandbox_mode` | `-s read-only` / `workspace-write` / `danger-full-access` | verified (flag) |
| `sandbox.network` | `config.sandbox_workspace_write.network_access` | `-c` | key verified; compiled on `workspace_write` only. On `read_only` and `full` no flag carries the network, so it is listed with its value; `allowlist` compiles to no network and is listed with `hosts`; `none`/`allowlist` on `full` is refused |
| `sandbox.approval` | `approval_policy` | `-c approval_policy=` | `never`, `on-request` verified; `always` refused (no `untrusted` in 0.160) |
| `hooks` `pre_tool` `deny` | removes the tool | — | compiles only where Codex can remove the tool (`web_fetch`); a deny on bash or the write tools is refused |
| `hooks` `ask`, `post_tool`, `pre_turn`, `post_turn` | — | — | listed |
| `planner.mode: none` | — | — | compiles (no plan tool); any other mode is listed |
| `subagents` | — | `--disable multi_agent` | every agent is listed; multi-agent is off |
| `stop_rule.max_seconds` | `limits.max_seconds` | the runner's kill timer | verified (bench) |
| `stop_rule.max_steps`, `model.budget` | — | — | listed: `max_turns` is not a 0.160 key, and there is no budget flag |
| `sandbox.fs`, `context_policy`, `memory`, `skills`, `bootstrap`, `evaluator`, tool `guidance` | — | — | listed |

`disabled_features` turns off what no manifest field declares: `apps`, `browser_use`,
`browser_use_external`, `computer_use`, `goals`, `image_generation`, `multi_agent`, `plugins`,
`remote_plugin`, `skill_mcp_dependency_install`, `skill_search`, `sleep_tool`, `tool_suggest`, `view_image`.
Each name is in `codex features list` of 0.160.0.

The `codex` base declares `workspace_write` and `network: none`, both of which Codex enforces, and no `fs` scope
(Codex reads the whole disk). Its config therefore lists no `sandbox.*`.

## Isolation in `ritma bench --target codex`

Each run is `codex exec --json --ephemeral --skip-git-repo-check --ignore-user-config --ignore-rules
--strict-config`, so the host's `config.toml` (its model, MCP servers, plugins, notify hook) and exec rules
stay out. Login still comes from `CODEX_HOME`. Known gap: Codex still loads the host's skills from
`~/.agents/skills` into the prompt (a `skills_instructions` developer message).

## Accounting

`codex exec --json` reports tokens on each `turn.completed` (`input_tokens`, `cached_input_tokens`,
`cache_write_input_tokens`, `output_tokens`, `reasoning_output_tokens`) and no cost. Under a ChatGPT login a
run is not metered in dollars, so `cost_usd` is null, `charged_usd` is 0 and `--max-total-usd` does not bound a
codex bench. Run count and `stop_rule.max_seconds` do. Codex reports no model-turn count, so `turns` is null.
`items` counts the log's item types: in the recorded bench run each shell call is a `command_execution` and
each apply_patch a `file_change`.

## Known-negative for bench

`tools: []` is the claude-code bench's broken manifest. The codex target refuses it, because Codex would still
have its shell and apply_patch. `examples/bench/codex-broken.yaml` is the capable manifest in the `read_only`
sandbox, which Codex enforces. The recorded run (`examples/bench/results/2026-11-05-codex-gpt-5.6-luna.txt`,
gpt-5.6-luna at low effort): capable 5/5, read_only 0/5. Each read_only run found the fix and reported that the
workspace is read-only.

## MCP and confinement

An MCP server runs its own I/O outside the CLI's sandbox. So with `sandbox.tier: read_only`, or `sandbox.network:
none` or `allowlist` (a server's own traffic is not held to the host list), any `{mcp: ...}` tool is refused, naming `tools[i].mcp`, unless the registry marks that server
`read_only_local: true` (read-only and local). No registered server is marked today.
