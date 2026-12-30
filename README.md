# Ritma

Ritma declares an agent harness (the loop around a model: tools, context and memory policy, planner, sub-agents, sandbox, stop rule and evaluator) as a data-only YAML manifest, validates it, and builds a new one as a small patch on a vetted base. It works and ships on its own:

```sh
pip install git+https://github.com/GenBrainAI/ritma.git
```

It learns from google-research/harness2 and deepseek-harness. Status: v1 in progress.

A Ritma harness is a YAML manifest, never code. It declares the 13 components of a harness (`model`, `tools`, `bootstrap`, `prompt`, `context_policy`, `memory`, `skills`, `planner`, `subagents`, `sandbox`, `hooks`, `stop_rule`, `evaluator`) and names a `base` harness from the vetted registry. A user manifest is a small patch: each component it omits is inherited whole from the base. Tools, MCP servers, model adapters, skills and bases may be named only by ids in [`ritma/registry.yaml`](ritma/registry.yaml). Hooks are declarative policy (`{on: pre_tool, tool: bash, action: deny}`), not programs.

## Validate a manifest

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/ritma --version                                     # prints: ritma 0.1.0
.venv/bin/ritma validate examples/claude-code-reviewer.yaml   # prints: OK reviewer
```

`ritma validate <file>` exits 0 and prints `OK <name>` when the manifest is valid. Otherwise it exits 1 and prints one line per error on stderr, each naming the field, for example:

```
tools[2].id: not in the vetted registry; known tools: bash, edit_file, ...
prompt.system: YAML tag !!python/object/apply:os.system is not allowed (line 4); a manifest is data only
hooks[0].run: code is not allowed ('run' key); a manifest is data only; hooks are declarative policy only: {on, tool, action}
```

It refuses: unknown keys; ids outside the registry; an unknown `base`; any explicit YAML tag (`!!python/...`, `!!js`, `!custom`, even `!!str`), checked on parser events before anything is constructed; keys that would carry a program (`run`, `script`, `command`, `exec`, `shell`, `code`, ...); strings that look like code (`<script`, `import os`, `require(`, `eval(`, a shebang, ...); duplicate keys and aliases. YAML booleans are only `true`/`false`, so `on:` stays a key.

The base harnesses are full manifests in [`ritma/bases/`](ritma/bases); [`examples/`](examples) has one patch per base.

## Build a run config

```sh
.venv/bin/ritma build examples/claude-code-reviewer.yaml --base claude-code             # JSON on stdout
.venv/bin/ritma build examples/claude-code-reviewer.yaml --base claude-code -o run.json  # prints: OK reviewer -> run.json
```

`ritma build` validates the manifest first (same errors and exit 1 as `ritma validate`; nothing is printed on stdout), fills each omitted component from its base, and prints the run config for the selected target: `--base claude-code` (default), `deepseek-harness`, `codex` or `cursor`. The Claude Code config below is data only:

| config key | from the manifest | Claude Code flag |
|---|---|---|
| `model` | `model.route` (adapter `anthropic` only) | `--model` |
| `system_prompt` | `prompt.system` + `prompt.guardrails` | `--system-prompt` |
| `tools` | `tools[].id`, through each registry tool's `claude_code` names | `--tools` |
| `allowed_tools` | `tools`, minus `pre_tool` `ask`/`deny` hooks; none when `sandbox.approval: always`; `mcp__<id>` per MCP tool | `--allowedTools` |
| `disallowed_tools` | `pre_tool` `deny` hooks | `--disallowedTools` |
| `mcp_servers` | `tools[].mcp`, through each registry server's `claude_code` entry | `--mcp-config` |
| `limits` | `stop_rule.max_steps` -> `max_turns`, `stop_rule.max_seconds` -> `max_seconds`, `model.budget.max_usd` -> `max_budget_usd` | `--max-turns`, a kill timer, `--max-budget-usd` |
| `effort` | `model.effort` (null when not declared) | `--effort` |
| `permission_mode` | `planner.mode: plan_mode` -> `plan`; null for any other mode, which is listed | `--permission-mode` |
| `agents` | each `subagents[i]` with `provider: fresh`, a `description`, a `prompt` and only session tools: `{name: {description, prompt, tools}}`, tools through the registry (omitted: inherits the session's); the `Agent` tool joins `tools` and `allowed_tools`. A session with no tools compiles no agent | `--agents` |

Every other declared field is listed under `not_compiled` in the config, with its value (for example `sandbox.network: none`). The claude-code config does not enforce them, so a consumer can refuse or enforce each one; nothing is dropped silently.

Left listed on purpose: a restricting `sandbox.*` (Claude Code's sandbox settings confine Bash subprocesses only;
Read, Edit, Write and WebFetch run in-process and `fs.read` cannot be narrowed to an allowlist, so a tier other
than `full`, a network other than `open`, `fs` scopes and `hosts` are reported for the consumer's fail-closed
gate; `tier: full` and `network: open` restrict nothing and are listed too, since every declared field is), `subagents[i]` with `provider: fork`
or `external` or without a `prompt`, `subagents[i]` naming a tool the session does not keep (in the recorded
2.1.318 runs each such call was denied, so it would run with fewer than declared), every `subagents[i]` when
the session has no tools (`tools: []` means no tools, not tools through an agent), `context_policy` (`--autocompact` takes a token window, not a fraction),
`memory`, `skills`, `bootstrap`, `model.budget.max_tokens`, `stop_rule.done/max_tokens/repeat_call_limit`,
tool `guidance` and `post_tool`/`pre_turn`/`post_turn` hooks. With `agents`, Claude Code's built-in agents
(general-purpose, Explore, Plan) are also reachable through the `Agent` tool; the config does not remove them.

### `--base codex`

`ritma build examples/codex-reviewer.yaml --base codex` compiles a patch on the `codex` base (adapter `openai`) for OpenAI's
Codex CLI, checked against Codex 0.160.0. [`docs/codex-target.md`](docs/codex-target.md) has the full table,
what was verified and how, and what is not. In short:

| manifest | run config | `codex exec` |
|---|---|---|
| `model.route`, `model.effort` | `model`, `config.model_reasoning_effort` | `-m`, `-c model_reasoning_effort=` |
| `prompt.system` + `guardrails` | `system_prompt` | `-c developer_instructions=` (after Codex's own instructions) |
| `tools` | `tools`: `bash` -> `exec_command`, `write_stdin`; `write_file`/`edit_file` -> `apply_patch`; reading tools run through `exec_command`; `web_fetch` -> `web_search` (open network only) | `-c web_search=` |
| `tools[].mcp` | `mcp_servers` (registry `codex` tables) | `-c mcp_servers.<id>.<key>=` |
| `sandbox.tier`, `.network`, `.approval` | `sandbox_mode`, `config.sandbox_workspace_write.network_access`, `approval_policy` | `-s`, `-c` |
| `stop_rule.max_seconds` | `limits.max_seconds` | a kill timer |

Codex 0.160 keeps its shell and `apply_patch` on whatever the features say, so the codex target refuses a
session without `bash`, a session without `write_file`/`edit_file` outside `sandbox.tier: read_only`, a deny
hook on either, `approval: always` (Codex dropped `untrusted`) and a restricted network on `full`. It lists
`todo` (no plan tool), `web_fetch` without open network, `allowlist` (compiled to no network), `sandbox.fs`,
`ask` hooks, `max_steps`, `model.budget` and `subagents` (multi-agent is disabled) under `not_compiled`.

### `--base cursor`

`ritma build examples/cursor-reviewer.yaml --base cursor` compiles a patch on the `cursor` base (adapter `cursor`) for Cursor's
CLI, `cursor-agent -p`, checked against cursor-agent 2026.09.26. The full table, with what was verified and
how, is in [`docs/cursor-target.md`](docs/cursor-target.md). cursor-agent takes no system prompt or permission
flags, so the config is data that `ritma bench` writes into files before each run:

| manifest | run config | cursor-agent |
|---|---|---|
| `model.route` | `model` | `--model` (effort is part of a Cursor model id; `model.effort` is listed) |
| `prompt.system` + `guardrails` | `system_prompt` | `.cursor/rules/ritma.mdc`, `alwaysApply: true` |
| `tools` | `permissions.allow`: `Read(**)` (all four reading tools), `Write(**)` (both writing tools), `Shell(*)`, `WebFetch(*)`, `Mcp(<id>:*)`; `deny`: every gate not kept | `cli-config.json` in a fresh `CURSOR_CONFIG_DIR` |
| `tools[].mcp` | `mcp_servers` | `.cursor/mcp.json`, `--approve-mcps` |
| `sandbox.tier`, `.approval` | `sandbox`, `approval_mode: allowlist` | `--sandbox`, `approvalMode` |
| `planner.mode: plan_mode` | `mode: plan` | `--mode plan` |

Refused, naming the field: a session that keeps part of the Read or Write group, a deny hook that splits one,
`read_only` with bash or a write tool, and `approval: always`.

## Resolve a manifest

To inspect the complete manifest before running it:

```sh
.venv/bin/ritma resolve examples/claude-code-reviewer.yaml
```

This prints YAML with all 13 components. Omitted components equal the registered
base's values; explicit components replace whole values, including empty lists.
The output retains the patch's name and omits `base`, so it describes the full
harness. Invalid patches are refused with field-specific errors and no YAML output.

**Sandbox posture: a base is unconfined unless its target enforces the confinement.** Each base declares only
the sandbox its own build target enforces, so a consumer that refuses unenforced restrictions (APU's
`ritma_not_compiled_gate`) can run every base as is. `claude-code` and `minimal` are `tier: full`,
`network: open`, with no `fs` scope: Claude Code enforces no sandbox on every tool, so that is how `claude -p`
runs them. `codex` is `workspace_write` with `network: none` (Codex enforces both). `cursor` is `workspace_write`
with `network: open` (cursor-agent's sandbox confines shell writes but leaves the network open). A patch may
still declare tighter limits: they are listed under `not_compiled`, and a consumer's gate refuses them. Every
build still reports every sandbox field it does not compile, with its value, the unrestricting `tier: full` and
`network: open` included, so a gate reads a value, never an absence; `ritma.build.unrestricting` names those two. Real
confinement on targets that cannot enforce it is a later step: an outer sandbox around the CLI.
`deepseek-harness` is the exception: its target lists its sandbox for its own launcher to enforce.

The registered bases are `claude-code`, `minimal`, `codex`, `cursor` and `deepseek-harness`. `deepseek-harness` is DeepSeek's
own agent loop, pinned in `ritma/registry.yaml` to one upstream commit and archive digest (MIT). It
resolves and validates. `ritma build --base deepseek-harness` compiles it into data: a run config whose
`profile_patch` is an overlay for upstream's headless profile, using fixed plugin ids and static values only,
with approval always fail-closed. Anything it cannot express is refused by name, and the rest is listed under
`not_compiled`. Nothing is installed or run; the launcher that runs it comes later. `ritma build --base claude-code` still refuses this base at `base`. A versioned name such as `deepseek-harness@<sha>` is refused; the pin is never user input.

## Improve a manifest

`ritma improve` probes data-only proposals on a fixed task set and returns one patch with its table:

```sh
ritma improve examples/improve/harness.yaml --tasks examples/improve/tasks.json \
  --proposals examples/improve/proposals/ --allow-widen tools --k 8 -o result.json
ritma improve-accept examples/improve/harness.yaml result.json   # the explicit step that changes the manifest
ritma improve-library                                            # read the selected improvement library
```

The example deliberately adds a tool, so it explicitly permits that change with
`--allow-widen tools`; widening requires this option for fixture probes too.

Each file in the proposals directory is one patch of whole components. It passes the same loader and schema as a
manifest, so a proposal holding code, or changing `name` or `base`, is refused and logged, and never probed.
A proposal that loses a task or gains none is rejected; the rest are composed in turn, and a step that loses
a task is dropped. `improve` never changes the manifest. `improve-accept` refuses if the manifest or the
result changed afterwards, and rewrites the manifest as plain YAML, so its comments are not kept. It also refuses a result that no
`improve` run in the library produced: the result's seal shows the file is intact, not who wrote it, so the
library is what accept trusts.

`--propose tools` adds generated proposals, with or without a proposals directory. From the manifest's
tools (its base's, when the patch omits them), it adds each vetted registry tool it lacks, and drops each
one it has, one per proposal. No model is involved. They are checked, probed and bounded by `--k` like files.

The library is also read back before each run. A patch it already rejected on the same manifest bytes,
tasks, mode and judge is marked `known-rejected` and is not probed again. A damaged library refuses the run and is left unchanged:
a line that is not a JSON object with a text `kind`, a proposal row without its `result_sha256`, or a digest
field that is not text.

The improvement library is `.ritma/improve-library.jsonl`, relative to the working
directory; `--library FILE` selects another. Read it with `ritma improve-library`
(or `ritma improve-library --library FILE`). Run records and refusals live separately
under `~/.ritma/runs`; read them with `ritma runs list --json` and
`ritma runs show RUN_ID --json` (`ritma runs --home DIR` selects another Ritma home).
Ritma creates each folder it needs (`~/.ritma`, `runs/`, `.ritma/bench/...`) 0700 and the library 0600;
a folder or library that already exists keeps its mode. The library must be a regular file: a symbolic or hard link or
a FIFO given as `--library` is refused before any probe runs. Upgrading: an earlier Ritma created `~/.ritma` and
`~/.ritma/runs` 0755, so run `chmod 700 ~/.ritma ~/.ritma/runs` once.
If a damaged library prevents a run, its refusal is saved in that run store and
the error prints the exact reader command. If saving the refusal also fails, the
error says so. Preserve the damaged file for inspection; retry the improve command
with `--library .ritma/improve-library-recovered.jsonl` naming a new, unused file.
This explicitly starts a fresh improvement history: use the same `--library` for
later `improve-library` and `improve-accept` commands. `improve-accept` accepts a result
only when the library it is given holds a run row matching that result and its digests, so a fresh, empty
library cannot authorize an earlier result until it contains a matching run row; accept existing results
with their original library.

`improve` works on any base with a build target. It probes what that target would show the model: for
`deepseek-harness`, the persona prompt and the enabled tool plugins of its `profile_patch`. The target follows
the manifest's base, or comes from `--base`. A proposal the target cannot express (for example `web_fetch`, or
`grep` without `glob` on deepseek-harness) is refused by name, through the target's own refusal.

The default probe is the offline fixture runtime (`model_calls: 0`). Its scores show the method on fixture
outputs, not how a model performs.

`--probe bench` probes on headless Claude Code instead: each probe runs the merged manifest on every task of
a bench task file (`--tasks`, the YAML `ritma bench` takes) and each task's check decides pass or fail.

```sh
ritma improve harness.yaml --probe bench --tasks examples/bench/tasks.yaml --proposals proposals/ \
  --max-total-usd 4 -o result.json
```

`--max-total-usd` is required. Every probed manifest must declare `model.budget.max_usd`; a probe is launched
only if the spend so far plus its worst case (that budget times the tasks) stays within the cap. A proposal
whose probe would not is `skipped`; if the input's own probe would not, the run is refused before any model
call. If the input's own probe is refused after some of its runs started (a later task's launcher does not
start), the `run-refused` row in the library keeps those runs' `model_calls` and `spent_usd`, and the error
prints them. The same patch is probed once per run, so composing a lone proposal reuses its probe. The rules are
the fixture probe's: a proposal must lose no task and gain one, known-rejected patches (same manifest bytes,
task file and fixture files) are not probed again, and `improve-accept` is the step that applies the patch.
A proposal may only keep or narrow the input's posture (each component judged against the input's own, its
base's when omitted): a wider sandbox `tier`, `network` or `approval`, an added host or `fs` path or a dropped
`fs` scope, an added tool or MCP server, an added `allow` hook or a dropped `deny`/`ask` hook, and a subagent
given more tools or a new `fork`/`external` subagent are each refused by name before any probe.
`--allow-widen COMPONENT` (sandbox, tools, hooks, subagents) lets your own proposal files and `--propose tools`
widen that component on purpose; a model's proposal never gets it. One probe is one sample of a model: a rejection the library remembers may be noise, and a gain may be too.
Proposals come from files, from `--propose tools`, or from a model: `--propose model --probe bench --rounds N`
asks claude-haiku-4-5, run with no tools (`--tools ""`), for at most `--k` patches per round from a context built
by an allowlist (the resolved manifest, registry ids, task ids and prompts, earlier rounds' patches with their
pass/fail vectors, rejected patches); a check output, test, protected or fixture file never reaches it, and a
context holding a line of one fails the run naming the file. Each reply document takes the same checks as a
proposal file. The proposer is charged against `--max-total-usd`; no call is made unless its budget plus one
probe's worst case fits.

The probe runs the manifest's build target (its base's, or `--base`); `--bin` or the target's variable picks the
binary. Codex and cursor-agent report no cost (a plan login is not metered in dollars), so on codex and cursor `--max-runs` is required
and `--max-total-usd` is refused: a probe is launched only if the runs so far plus its tasks stay within
`--max-runs`. `--max-runs` bounds claude-code too, alongside the spend cap.

```sh
ritma improve weak-codex.yaml --probe bench --tasks examples/bench/tasks.yaml --proposals proposals/ --max-runs 10
```

## Bench manifests on real runs

`ritma bench` is a real probe: it runs each manifest on headless Claude Code against a task set and judges
each task with an executable check.

Each check runs as pytest in the Python that runs `ritma`, so install the `bench` extra first; without pytest
the bench is refused in one line (exit 1) before any check or model call:

```sh
pip install 'ritma[bench] @ git+https://github.com/GenBrainAI/ritma.git'   # or, in a checkout: pip install -e '.[bench]'
```

`ritma bench` and `ritma improve --probe bench` run on macOS and Linux. On Windows they are refused in one line
(exit 1) before any check or model call, because a run is stopped through its POSIX process group; `validate`,
`build`, `resolve` and the offline fixture probe work on all three.

```sh
ritma bench examples/bench/capable.yaml examples/bench/broken.yaml --tasks examples/bench/tasks.yaml \
  --max-total-usd 5 -o result.json
```

The task file is the evaluator's input, not a manifest, so it holds check commands. Each task names a
`fixture` directory, a `prompt`, a pytest `check` argv, optional `protect` files, and two required lists:
`editable`, the globs of the only files a run's edits are carried from, and `expect_tests`, the test ids
(`module::name`) its report must hold. Before any model call each check runs on the untouched fixture and must
fail; a task whose check passes there is refused by name.

How a run is judged:

- **By allowlist.** The check never runs in the agent's workspace. It runs on a private pristine copy of the
  fixture, taken before the agent starts, into which only changed regular files matching `editable` are carried.
  Globs are path-segment aware (`*` never crosses `/`, `**` spans segments) and case-folded, since macOS paths are
  case-insensitive. Every other change, a new file anywhere included, is refused and recorded (`refused_changes`).
- **A second layer**, also case-folded, refuses even an editable path that is a `protect` file, test infrastructure
  (`conftest.py`, `pytest.ini`, `.pytest.ini`, `pytest.toml`, `.pytest.toml`, `tox.ini`, `setup.cfg`, `setup.py`,
  `pyproject.toml`, `sitecustomize.py`, any `.pth`), a CLI's steering file, a test file (under `tests/`, or
  `test_*`), or a new top-level module named like any module the check's interpreter can import. A symlink or a
  special file (a FIFO) is refused and never followed or opened. A deleted or renamed protected file fails the run.
- **From the report.** The check runs with `--junitxml` to a path outside its directory. It passes only when that
  report exists and holds exactly `expect_tests`, each passed; the exit code is recorded, not trusted. A test file
  that calls `os._exit(0)`, or an `atexit` exit in the package, cannot pass a run.
- **In a minimal environment.** The check gets PATH, LANG and a fresh HOME and TMPDIR, no host variable.

The agent's own code still runs inside the check (it is what is being tested), so it could tamper with the
report from inside the test process; confining that run is the outer sandbox's job.

A fixture holding files a CLI reads as instructions or settings (`.cursor/`, `.codex/`, `.claude/`, `AGENTS.md`,
`AGENTS.override.md`, `CLAUDE.md`, `CLAUDE.local.md`, `.cursorrules`, `.cursorignore`, `.mcp.json`, at any depth,
case-folded) is refused at load: every cursor run gets `--trust`, so its workspace is trusted.

Each CLI run gets an environment allowlist: PATH, HOME, user, locale, terminal, proxy and CA-bundle variables, plus
that CLI's own login variables (`ANTHROPIC_*` and `CLAUDE_CODE_OAUTH_TOKEN` for claude, `OPENAI_API_KEY`/`CODEX_HOME`
for codex, `CURSOR_API_KEY` for cursor). A Claude subscription user without an API key exports the token
`claude setup-token` prints as `CLAUDE_CODE_OAUTH_TOKEN`; with `ANTHROPIC_API_KEY` also set, claude uses the key.
No other `CLAUDE_CODE_*` variable passes. No `AWS_*`, `GITHUB_TOKEN` or other key reaches it. `RITMA_PASS_ENV` (name globs) passes more
through on purpose. HOME is the real home, because each CLI logs in from it, so a CLI whose sandbox allows reads
can read `~/.aws`, `~/.ssh` and the like. The agent gets its own TMPDIR inside the run's directory, and when it
stops, its whole process group is killed and reaped, so nothing it left running can touch the check.

Each manifest is built for claude-code and its config becomes `claude -p` flags (stream-json output, model,
system prompt, tools, allowed/disallowed tools, MCP config, turn and budget limits, effort, permission mode,
agents), with `--strict-mcp-config --setting-sources ""` so the host's MCP servers, plugins and user
settings stay out, and so do the work dir's own `.claude` settings, which the agent could write; and without the variables of an enclosing Claude Code session. Each run gets a fresh copy
of the fixture in a temporary directory and a kill timer from `limits.max_seconds` (600 when not declared).
Its stream-json log, argv, check output and final workspace are kept under `.ritma/bench/<run>/`. The result
records per task: pass, seconds, and turns, cost and tokens over every result event of the stream. A run with
background agents emits one result event per main-loop segment (`result_events` counts them): turns and `usage`
tokens (main thread) are summed, while `total_cost_usd` and `modelUsage` are the session's running totals,
subagents included, so cost is the largest and `session_tokens` the last. The table compares the manifests
per task. With `--max-total-usd`, a run starts only if the spend so far plus its `model.budget.max_usd` stays
within the cap (every manifest must declare `model.budget.max_usd`, and a target that reports no cost, codex or
cursor, takes no cap: both are refused in one line, exit 1, before any run), so a run can overshoot only by
what it reports beyond its own budget; each row's `charged_usd` is what counted (a killed run with no result event,
or a reported cost that is not a finite number >= 0, has cost unknown and is charged its whole budget). `--claude` (or `$RITMA_CLAUDE`) picks the binary; the tests use a
fake that prints recorded stream-json and never call a model. A launcher that does
not start has zero model calls and zero charge, names the launch failure, and makes
`bench` exit 1. A refused run (no login for the isolated CLI, no OS layer for a restricting `sandbox.fs`, a
task whose check already passes on its fixture) also makes `bench` exit 1; the table and the `-o` file are still
written. So does a run that ends without a verdict (`ERROR` in the table), and a bench in which no run took place,
for example a `--max-total-usd` too small for the first one. A run that fails its check is a result, and exits 0;
so does a bench that the spend cap stopped after at least one run. Inside the OS layer (a compiled `sandbox.fs`) the layer's own last step reports whether it
reached the CLI, on a pipe the CLI never holds: only a layer refusal or a failed exec of the CLI is uncharged,
and a CLI that started and ended without a result is charged its whole budget, whatever it printed or exited
with. A run stopped by the declared step limit reports
`stop_rule.max_steps=N reached` in the table and the task's JSON `reason`, not just
`error_max_turns`; a successful run under the same limit does not claim it was reached. `examples/bench/` has five tasks, a capable
manifest and a `tools: []` known-negative, and a recorded result in `results/`.

`--target codex` runs the manifests on `codex exec --json` instead (`ritma/runtimes.py`; `--bin` or
`$RITMA_CODEX` picks the binary), with `--ignore-user-config --ignore-rules` so the host's Codex config stays
out. Codex reports tokens and no cost, so `bench --target codex --max-total-usd`
is refused before any run (exit 1). Use the number of tasks/manifests and
`stop_rule.max_seconds` to bound the run; `improve --probe bench` uses `--max-runs`. Its known-negative is `examples/bench/codex-broken.yaml`, the capable manifest in
the `read_only` sandbox, because the codex target refuses `tools: []`. Recorded run on gpt-5.6-luna:
capable 5/5, read_only 0/5 (`results/2026-11-05-codex-gpt-5.6-luna.txt`).

`--target cursor` runs `cursor-agent -p --output-format stream-json` (`$RITMA_CURSOR` or `--bin` picks the
binary). Before each run its runtime writes `cli-config.json` into a fresh `CURSOR_CONFIG_DIR`, and the rule
and MCP files into the workspace. Cursor reports tokens and no cost. Its known-negative is
`examples/bench/cursor-broken.yaml`, which keeps only the reading tools, so Write and Shell are denied.

## Replay a bench run

```sh
ritma bench-replay .ritma/bench/<run>/<i>-<manifest>/<task>            # prints each step's input digest
ritma bench-replay .ritma/bench/<run>/<i>-<manifest>/<task> --inputs   # and each rebuilt input
```

`bench-replay` rebuilds, step by step, the model-visible input of a run from its `argv.json` and
stream-json log. A step is one model response: the assistant events sharing a `message.id` in one
thread (the main loop, or a subagent named by `parent_tool_use_id`). Step k's input is the thread's opening
message (`-p`, or the prompt of the `Agent` call that started the subagent), its system prompt
(`--system-prompt`, or the agent's `--agents` prompt) and tools (the init event's), and every earlier
step's assistant blocks (thinking included) and tool results. It fails, naming the step, when a tool call
has no result before the next step of its thread, a result answers a call its step did not make, or a
subagent thread has no call that started it. `bench` writes each run's step digests to `replay.json`;
replay compares them, so removing any model-visible entry of the log (a thinking or text block too) fails
at the first step it changes. A run without `replay.json` gets the structural checks only.

What stream-json does not expose, so no replay from it can rebuild, and each step names instead of
filling in (`hidden`): the system text Claude Code adds to `--system-prompt` (environment, tool definitions
and descriptions, memory, skills, the user's `~/.claude` agents), a built-in agent's system prompt, and the
user turn that wakes the main loop after a background task. Tools are names, not schemas. So replay shows
that the log is complete and consistent with the argv, not that it is byte-for-byte the API request; that
needs the requests themselves (a key proxy, which needs an API key; `--bare` needs one too).

A codex run (`--target codex`) is rebuilt from its argv and `codex exec --json` log by
`ritma/replay_targets.py`, in the same shape. Its log marks no model-call boundary, so a step is one completed
item (an agent message, a shell command, a file change, an MCP call), and step k's input is the prompt after
`--` under the argv's `developer_instructions`, plus every earlier item. It fails, naming the step, when a
started item never completes or completes as another type. Codex's own warning items are left out. Hidden:
Codex's base instructions, tool definitions, environment context and host skills; which items one model call
produced; and, in code mode, the script the model passed to `exec` (only the commands and patches it ran show).

A cursor run (`--target cursor`) is rebuilt the same way. A step is one model call, named by the
`model_call_id` its tool calls carry; assistant text carries no id and joins the next model call, or a final
step. Step k's input is the prompt after `--` under the rule text the runtime wrote (read back from the run's
`workspace/.cursor/rules/ritma.mdc`), plus every earlier step's text, calls and results. It fails, naming the
step, when a call has no result before the next step or a result answers a call no step made. Hidden: Cursor's
own system prompt, tool definitions and environment, and thinking, which is streamed with no model call id
and left out. A Cursor subagent's own model calls show only inside its call's result.

## Run limits the launcher enforces

Upstream deepseek-harness has no step limit, so `ritma.limits.StepLimit(max_steps)` reads its headless `--json`
stream line by line. It counts only `{"type": "status", "phase": "step_start"}` events and answers `stop` when
step N+1 starts. That step may already have sent its model request, so the counter bounds the steps that
complete, not the requests sent. It is data only: no launcher runs it yet.

## Run the tests

```sh
.venv/bin/pytest
```

## Related projects (optional)

- [APU](https://github.com/GenBrainAI/apu) can run Claude Code with a Ritma manifest (`harness: {name: ritma, manifest: ...}` in its `agent.yaml`): it calls `ritma build ... --base claude-code` and turns the config into `claude` flags. Optional for both sides; Ritma does not need APU.

## Component boundaries

Ritma, APU and APUQ are separate components, each usable alone. APU can
optionally select a Ritma manifest as its processor harness.

## Pinned source inspection

A DeepSeek base is in development. The current command verifies source archive
integrity only; it does not install or enable the base:

```sh
ritma verify-source deepseek-harness upstream.tar.gz --commit 687f282e8625c6b8d11ff58211a90524be2e4317
```

It returns `runtime_enabled: false` and refuses changed commits or archive bytes.

## Key proxy component

The [key proxy operator guide](docs/operating/key-proxy.md) covers Python startup,
fixed refusals, buffered SSE and the remaining launcher/provider/sandbox gates.

## License

Ritma is developed by Moshe Beeri. The code is licensed under the [Apache License 2.0](LICENSE); see [NOTICE](NOTICE)
for the copyright. The license does not cover the Ritma name, logos or other branding.
