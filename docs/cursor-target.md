# The `cursor` build target

`ritma build --base cursor` compiles a manifest on the `cursor` base into a run config for Cursor's CLI
(`cursor-agent -p`). `ritma bench --target cursor` runs it. The discipline is the same as for codex: the
config is data only, a value cursor-agent cannot express is refused by field, and everything declared but
not enforced is listed under `not_compiled` with its value.

Checked against **cursor-agent 2026.09.26-dd393fe** (`cursor-agent --version`), logged in to a team account, on
2026-11-05.

## How cursor-agent takes its settings

cursor-agent has flags for the model, print mode, output format, sandbox, plan mode and MCP approval, but none
for a system prompt or permissions. Those it reads from files, so the run config is data that the runtime
(`ritma.runtimes.cursor_prepare`) writes before each run:

- `cli-config.json` (`permissions.allow`, `permissions.deny`, `approvalMode`) in a fresh directory named by
  `CURSOR_CONFIG_DIR`, beside the workspace. The bundle resolves the config directory as `CURSOR_CONFIG_DIR`,
  else `$XDG_CONFIG_HOME/cursor`, else `~/.cursor`. Login still works with a fresh directory
  (`cursor-agent status`), and the host's `~/.cursor/cli-config.json` (its own allowlist and model) stays out.
- `.cursor/rules/ritma.mdc` in the workspace, with `alwaysApply: true` front matter, holding the system prompt
  and guardrails.
- `.cursor/mcp.json` in the workspace, under `mcpServers`.

## How it was checked

Each probe ran `cursor-agent -p --output-format stream-json --model gemini-3.7-flash-low --trust` in a temp
workspace with its own `CURSOR_CONFIG_DIR`. That is eight tiny calls of about 10–20k input tokens each.

| what | probe | observed |
|---|---|---|
| rule file reaches the model | rule "End every reply with the exact token RITMA-RULE-OK" | reply ended with `RITMA-RULE-OK` |
| headless allowlist, empty | `allow: []`; run `echo`, create `new.txt` | shell call **rejected**; the edit tool **created** the file (edits are not gated by the allowlist) |
| `Shell(*)` allows any command; `Write(**)` deny | `allow: [Shell(*)]`, `deny: [Write(**)]` | shell `RITMA_42`; edit result `writePermissionDenied` ("Blocked by permissions configuration") |
| `Read(**)` deny | `deny: [Read(**)]`; grep, read, list | read `Permission denied`; grep and glob returned nothing (`totalFiles: 0`) for files that exist |
| `--sandbox enabled` | allowed shell writes inside, in `/tmp` and in `~/…` | inside: written; `/tmp`: written; outside `/tmp`: `operation not permitted` |
| `--sandbox enabled`, network | allowed shell `curl https://example.com` | `200`: the network stays open |
| MCP | workspace `.cursor/mcp.json` (registry `filesystem`), `allow: [Mcp(filesystem:*)]`, `--approve-mcps` | `mcpToolCall` `filesystem` `list_directory` returned `[FILE] ritma-mcp-marker.txt` |
| `--` before the prompt | prompt starting with `-` | arrived as the user message unchanged |

`approvalMode` values come from the bundle: `allowlist`, `unrestricted`, `auto-review`.

## Mapping

| manifest field | run config key | cursor-agent | status |
|---|---|---|---|
| `model.adapter` | (refusal) | only `cursor` builds | Ritma rule |
| `model.route` | `model` | `--model` | verified (bench) |
| `model.effort` | — | part of the model id (`-low`, `-high`) or a `[effort=…]` parameter | listed |
| `prompt.system` + `guardrails` | `system_prompt` | `.cursor/rules/ritma.mdc`, `alwaysApply: true` | verified (probe). Added to Cursor's own instructions; it does not replace them |
| `read_file`, `list_dir`, `grep`, `glob` | `permissions` `Read(**)` | `cli-config.json` | verified: one permission gates all four, so a partial set is refused |
| `write_file`, `edit_file` | `permissions` `Write(**)` | `cli-config.json` | verified (deny). The allow side is moot: edits run without an allow entry |
| `bash` | `permissions` `Shell(*)` | `cli-config.json` | verified (allow runs any command; without it, rejected) |
| `web_fetch` | `permissions` `WebFetch(*)` | `cli-config.json` | **unverified**: the `*` domain form was not probed |
| `todo` | — | Cursor's todo tool has no permission | listed |
| `tools[].mcp` | `mcp_servers`, `permissions` `Mcp(<id>:*)` | `.cursor/mcp.json`, `--approve-mcps` | verified for stdio `filesystem`; whether the `Mcp(...)` allow is needed beside `--approve-mcps` was not isolated; the `url` form (github) is unverified |
| every gate the session does not keep | `permissions.deny` | `cli-config.json` | `Shell`, `Write`, `Read` verified; `WebFetch` unverified |
| `sandbox.approval: never` | `approval_mode: allowlist` | `approvalMode` | verified: headless, what is not allowed is rejected |
| `sandbox.approval: on_request` | — | — | listed (nobody answers in `-p`; it behaves as `never`) |
| `sandbox.approval: always` | (refusal) | — | refused: allowlisted tools run without asking |
| `sandbox.tier: workspace_write` | `sandbox: enabled` | `--sandbox enabled` | verified: shell writes outside the workspace and `/tmp` fail |
| `sandbox.tier: full` | `sandbox: disabled` | `--sandbox disabled` | flag from `--help` |
| `sandbox.tier: read_only` | `sandbox: enabled` | — | builds only for a session without bash and write tools (then nothing can write: verified). Cursor's own `workspace_readonly` sandbox type exists in the bundle but was not verified, so read_only with a shell or write tool is refused |
| `sandbox.network` | — | — | always listed with its value. With `--sandbox enabled` a shell `curl https://example.com` returned 200, so the sandbox leaves the network open (probe, 2026-11-05): `open` is what runs and restricts nothing; `none` and `allowlist` are not enforced |
| `sandbox.hosts`, `fs` | — | — | listed |
| `hooks` `pre_tool` `deny` | moves the tool's gate to `deny` | — | compiles; a deny that splits a Read or Write group is refused |
| other hooks | — | — | listed |
| `planner.mode: plan_mode` | `mode: plan` | `--mode plan` | flag from `--help`; read-only enforcement in plan mode **unverified** |
| `planner.mode: none` | — | — | compiles; other modes are listed |
| `stop_rule.max_seconds` | `limits.max_seconds` | the runner's kill timer | verified (bench) |
| `stop_rule.max_steps`, `model.budget`, `subagents`, `context_policy`, `memory`, `skills`, `bootstrap`, `evaluator`, tool `guidance` | — | — | listed |

## Tools the target cannot gate

Cursor offers tools no permission covers: its subagent (`taskToolCall`), `askQuestion` (rejected in `-p`), MCP
tool discovery (`getMcpToolsToolCall`) and a todo list. `subagents` is listed under `not_compiled`, but the model
can still spawn Cursor's own subagent. In the recorded bench run that subagent ran under the session's
permissions: its writes and shell calls were denied as well.

## Isolation gaps (not verified)

- A host-level `mcp.json` would only stay out if Cursor reads it from the config directory. This host has none,
  so that was not tested.
- `~/.cursor/skills` and any team rules may still reach the model.
- `--sandbox enabled` leaves `/tmp` writable.

## Accounting

The stream-json `result` event carries `usage` (`inputTokens`, `outputTokens`, `cacheReadTokens`,
`cacheWriteTokens`) and no cost, so `cost_usd` is null and `--max-total-usd` does not bound a cursor bench. Run
count and `stop_rule.max_seconds` do. There is no turn count either, so `turns` is null. `items` counts
completed tool calls by kind (`shellToolCall`, `editToolCall`, `readToolCall`, `grepToolCall`, ...).

## Known-negative for bench

The `cursor` base declares `workspace_write` and `network: open`. Its config lists only `sandbox.network: open`,
which restricts nothing. `examples/bench/cursor-broken.yaml` keeps only the four reading tools in `read_only`. The target denies
`Write(**)`, `Shell(*)` and `WebFetch(*)`, and cursor-agent enforces the first two (the probes above).

The recorded run (`examples/bench/results/2026-11-05-cursor-gemini-3.7-flash-low.txt`, gemini-3.7-flash-low):
capable 5/5, read-only 0/5. Every edit returned `writePermissionDenied` and every shell call
`permissionDenied`, and no workspace changed.

## MCP and confinement

An MCP server runs its own I/O outside the CLI's sandbox. So with `sandbox.tier: read_only`, or `sandbox.network:
none` or `allowlist` (a server's own traffic is not held to the host list), any `{mcp: ...}` tool is refused, naming `tools[i].mcp`, unless the registry marks that server
`read_only_local: true` (read-only and local). No registered server is marked today.
