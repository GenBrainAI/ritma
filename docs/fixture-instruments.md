# Offline record, replay and comparison

These instruments use the built-in `ritma-fixture` runtime and make zero model
calls. They never execute tools, MCP servers, third-party runtimes or manifest
programs. They exercise trace integrity and comparison plumbing; they do not
show that a replay or a comparison of real runs works for Claude, APU or any other production runtime.

Use a manifest accepted by `ritma build --base claude-code`:

```sh
ritma fixture-record examples/claude-code-reviewer.yaml --input 'hello' > trace.json
ritma fixture-replay trace.json
ritma fixture-evaluate left.yaml right.yaml tasks.json --mode echo-system
```

Replace the example path with your manifest. Each command prints JSON; refusal
prints an error to stderr and exits 1. A successful evaluation exits 0 even when
some tasks fail: inspect each score and the right-minus-left score delta.

The runtime's entire visible input is the recorded system/user message list and
tool/MCP declarations. The system text includes compiled guardrails. All strings
are preserved, including Unicode and whitespace. Config, original manifest,
fixture mode, output and canonical SHA-256 digests accompany each record. The
fixture only echoes the user message (`echo-user`, default) or system message
(`echo-system`); it never invokes a declared tool. Hidden provider prompts,
provider tool schemas, compaction and multi-turn execution are not represented.

Replay rebuilds the config with the installed registry, reconstructs the input,
reruns the fixture, and compares the complete record. A changed registry, input,
output or metadata refuses. Digests detect accidental changes, not authenticity:
anyone able to replace the whole record can create another consistent record.
Trace contents include prompts and task text; use synthetic fixture data.

Tasks are a nonempty JSON array, with unique nonempty IDs and exactly these
string fields:

```json
[{"id":"one","input":"question","expected":"correct"}]
```

Both manifests use the same task list, mode and `fixture-exact` scorer (strict
string equality). The report contains every task's expected answer and full
trace, manifest digests, task-set digest, totals, scores and score delta. To
exercise a known-negative, use `echo-system` with system prompts `correct` and
`incorrect`: the first scores 1 and the second 0. Tampering with a recorded
output must make replay exit 1. Empty/malformed/duplicate-ID task sets refuse;
duplicate JSON keys refuse rather than silently selecting a value.
