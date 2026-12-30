"""``ritma improve --propose model``: a model writes proposal patches.

The proposer sees one structure, built by ``context`` from an allowlist: the resolved manifest and the vetted
registry ids, each task's id and prompt, the earlier rounds' probed patches with their pass/fail vectors,
and the patches the library already rejected. Never the grader: no check argv or output, no test, protected
or fixture file, no run log, workspace, cost, tokens or turns. ``guard`` then fails the build, naming the
source, if any line of a check output, test file or fixture file occurs in the serialized context
(Harness²'s leak assert as a known-negative).

The proposer runs on headless Claude Code (claude-haiku-4-5) with no tools: its config is the claude-code build
of a ``tools: []`` manifest (``--tools ""``, no ``--agents``), and a run whose init event lists any tool is
refused. Its reply is YAML text only; each document goes through the same checks as a proposal file, so
code, tags and ids outside the registry are refused by name and never probed. It is charged against
``--max-total-usd``; a call is never launched unless that call's budget plus one probe's worst case fits.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import yaml

from ritma.build import build
from ritma.private import open_private, private_dirs, write_private
from ritma.registry import registry
from ritma.resolve import resolve

MODEL = "claude-haiku-4-5"
MAX_USD = 0.15  # one proposer call's budget (--max-budget-usd)
MAX_SECONDS = 180
MIN_LINE = 16  # lines shorter than this are too common to be evidence of a leak
SYSTEM = (
    "You improve an agent harness declared as a YAML manifest of 13 components. You are given the manifest, the "
    "vetted registry ids it may use, the tasks it is measured on (id and prompt only), the patches already tried "
    "with which tasks each passed, and patches already rejected. Propose patches that should pass more tasks "
    "without losing any. A patch is a YAML mapping whose keys are component names (model, tools, bootstrap, prompt, "
    "context_policy, memory, skills, planner, subagents, sandbox, hooks, stop_rule, evaluator); each value replaces "
    "that whole component and must be valid for it. Use only registry ids. Output only YAML: one patch per "
    "document, documents separated by a line holding ---. No prose, no code fences, no code."
)
ALLOWED = {"manifest", "registry", "tasks", "history", "rejected", "k"}
TASK_KEYS = {"id", "prompt"}
HISTORY_KEYS = {"round", "patch", "passed", "total", "tasks"}


class LeakError(ValueError):
    """The proposer's context holds text from the grader; the message names the source file."""


def _manifest_config() -> dict:
    manifest = {"name": "ritma-proposer", "base": "minimal",
                "model": {"adapter": "anthropic", "route": MODEL, "budget": {"max_usd": MAX_USD}},
                "prompt": {"system": SYSTEM}, "tools": [], "subagents": [],
                "stop_rule": {"max_steps": 2, "max_seconds": MAX_SECONDS}}
    config, errors = build(manifest, "claude-code")
    if errors:  # pragma: no cover - a fixed manifest, tested
        raise ValueError("; ".join(map(str, errors)))
    return config


def proposer_config() -> dict:
    """The proposer's claude-code run config: no tools, no agents, its own budget."""
    return _manifest_config()


def context(manifest_text: str, tasks: list[dict], history: list[dict], rejected: list[dict], k: int) -> dict:
    """The proposer's whole input, built from the allowlist only."""
    full, errors = resolve(manifest_text)
    if errors:
        raise ValueError("; ".join(map(str, errors)))
    reg = registry()
    out = {
        "manifest": full,
        "registry": {"adapters": sorted(reg.adapters), "tools": sorted(reg.tools), "mcp_servers": sorted(reg.mcp_servers),
                     "skills": sorted(reg.skills)},
        "tasks": [{"id": t["id"], "prompt": t["prompt"]} for t in tasks],
        "history": [{"round": h["round"], "patch": h["patch"], "passed": h["passed"], "total": h["total"],
                     "tasks": dict(h["tasks"])} for h in history],
        "rejected": [dict(p) for p in rejected],
        "k": k,
    }
    _check_keys(out)
    return out


def _check_keys(ctx: dict) -> None:
    if set(ctx) - ALLOWED:
        raise LeakError(f"context: keys outside the allowlist: {sorted(set(ctx) - ALLOWED)}")
    for task in ctx["tasks"]:
        if set(task) != TASK_KEYS:
            raise LeakError(f"context.tasks: a task carries {sorted(set(task) - TASK_KEYS)}")
    for row in ctx["history"]:
        if set(row) != HISTORY_KEYS or not all(isinstance(v, bool) for v in row["tasks"].values()):
            raise LeakError("context.history: a row carries more than the patch and its pass/fail vector")


def grader_sources(task_root: Path, tasks: list[dict], logs: list[Path] = ()) -> dict[str, str]:
    """{file: text} the proposer must never see: every fixture file (tests and protected files included), the
    check argv, and every check output under the probe logs."""
    sources: dict[str, str] = {}
    for task in tasks:
        fixture = task_root / task["fixture"]
        for path in sorted(fixture.rglob("*")):
            if path.is_file():
                sources[str(path)] = path.read_text(encoding="utf-8", errors="replace")
        sources[f"{task['id']}: check"] = " ".join(task["check"])
    for log in logs:
        for path in sorted(Path(log).rglob("check.txt")):
            sources[str(path)] = path.read_text(encoding="utf-8", errors="replace")
    return sources


def guard(ctx: dict, sources: dict[str, str]) -> str:
    """The serialized context, or LeakError naming the first source one of whose lines occurs in it."""
    body = json.dumps(ctx, sort_keys=True, ensure_ascii=False)
    plain = json.dumps(ctx, sort_keys=True, ensure_ascii=False, indent=None).replace("\\n", "\n")
    for name, text in sources.items():
        for line in text.splitlines():
            line = line.strip()
            if len(line) >= MIN_LINE and (line in plain or json.dumps(line)[1:-1] in body):
                raise LeakError(f"{name}: its text {line[:40]!r} is in the proposer's context")
    return body


def prompt(ctx_body: str, k: int) -> str:
    return (f"Propose at most {k} patches as YAML documents separated by ---.\n\nContext (JSON):\n{ctx_body}\n")


def split_reply(text: str) -> list[str]:
    """The YAML documents of a reply; code fences are dropped, nothing else is interpreted."""
    text = re.sub(r"^```[a-zA-Z]*\s*$", "", text or "", flags=re.M)
    docs = [d.strip() for d in re.split(r"^---\s*$", text, flags=re.M)]
    return [d + "\n" for d in docs if d]


class Proposer:
    """Calls the model once per round, charging ``ledger`` (``spent``, ``cap``, ``charge``)."""

    def __init__(self, claude: str, logs: Path, env: dict[str, str], ledger):
        self.claude, self.logs, self.env, self.ledger = claude, Path(logs), env, ledger
        self.calls, self.runs = 0, []

    def affordable(self, reserve: float) -> bool:
        """One call's budget plus one probe's worst case (``reserve``) must fit under the cap."""
        return self.ledger.spent + MAX_USD + reserve <= self.ledger.cap

    def __call__(self, ctx_body: str, k: int, round_no: int, reserve: float = 0.0) -> list[tuple[str, str]]:
        from ritma import bench
        if not self.affordable(reserve):
            raise bench.OverBudget(f"--max-total-usd {self.ledger.cap}: spent ${self.ledger.spent:.4f}; a proposer "
                                   f"call (${MAX_USD}) plus one probe (${reserve:.4f}) does not fit")
        config = proposer_config()
        cmd = bench.argv(config, prompt(ctx_body, k), self.claude)
        if "--agents" in cmd or cmd[cmd.index("--tools") + 1] != "":
            raise ValueError("proposer: its run must have no tools and no agents")  # pragma: no cover - fixed config
        out = self.logs / f"proposer-round-{round_no}"
        private_dirs(out)                       # every level under the logs 0700
        write_private(out / "argv.json", json.dumps(cmd, indent=2) + "\n")   # record files 0600
        with open_private(out / "stream.jsonl") as log, open_private(out / "stderr.txt") as err:
            try:
                subprocess.run(cmd, cwd=out, env=self.env, stdin=subprocess.DEVNULL, stdout=log, stderr=err,
                               timeout=MAX_SECONDS + 30)
            except subprocess.TimeoutExpired:
                pass
        self.calls += 1
        acc = bench.accounting(out / "stream.jsonl")
        # No result event, or a cost that is not a finite number >= 0: the call's whole budget.
        charged = acc["cost_usd"] if bench.usd_cost(acc["cost_usd"]) else MAX_USD
        self.ledger.charge(charged)
        events = [json.loads(line) for line in (out / "stream.jsonl").read_text(encoding="utf-8").splitlines()
                  if line.strip().startswith("{")]
        init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), None)
        self.runs.append({"round": round_no, "charged_usd": round(charged, 6), "logs": str(out),
                          "init_tools": None if init is None else init.get("tools")})
        if init is None or init.get("tools"):
            raise ValueError(f"proposer round {round_no}: its run offered tools {init and init.get('tools')}; "
                             "the proposer must have none, so its reply is not used")
        reply = next((e.get("result") for e in reversed(events) if e.get("type") == "result"), None) or ""
        write_private(out / "reply.yaml", reply)
        return [(f"model-r{round_no}-{i + 1}", doc) for i, doc in enumerate(split_reply(reply)[:k])]


def patch_digest(patch: Any) -> str:
    import hashlib
    return hashlib.sha256(yaml.safe_dump(patch, sort_keys=True).encode()).hexdigest()
