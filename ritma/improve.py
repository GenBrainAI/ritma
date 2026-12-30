"""``ritma improve``: Propose, Probe, Compose over data-only patches. Harness2 informs the method.

A proposal is one YAML file holding whole components, the same shape as a patch. It passes the
manifest loader and schema like any manifest, so code never reaches a probe. Each valid proposal is
probed alone against the input on a fixed task set; those that lose no task and gain at least one
are composed in order, and a step that loses a task or gains none is dropped. The result is one patch
and its table. The manifest is not changed; only ``improve-accept``, an explicit command, applies it.

The default probe is the fixture runtime, so model_calls is 0 and the scores show the method, not a
model. ``--probe bench`` probes on a real CLI instead (``bench.Probe``): each probe runs the manifest on a
bench task set judged by executable checks, under a total spend cap (claude-code) or a run cap (codex, whose
CLI reports no cost).
Proposals come from files; a proposer that calls a model is a later step behind a credential.
Every outcome, refusals included, is one row in an append-only JSON Lines library.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

import yaml

from ritma import fixtures
from ritma.errors import ValidationError
from ritma.loader import load
from ritma.private import open_private, private_dirs
from ritma.registry import registry
from ritma.resolve import resolve
from ritma.schema import COMPONENTS, validate

JUDGES = ("exact", "contains")
PROPOSERS = ("tools", "model")
LIBRARY = ".ritma/improve-library.jsonl"
MAX_PROPOSAL_BYTES = 1024 * 1024
VERSION = 1


def _merge(data: dict, patch: dict) -> dict:
    return {**data, **patch}


WIDENABLE = ("sandbox", "tools", "hooks", "subagents")


def _check_patch(data: dict, text: str, allow_widen=()) -> tuple[dict | None, list[ValidationError]]:
    """(patch, errors) for one proposal's text. A patch replaces whole components and nothing else."""
    patch, errors = load(text)
    if errors:
        return None, errors
    if not isinstance(patch, dict) or not patch:
        return None, [ValidationError("", "a proposal must be a nonempty mapping of components")]
    errors = [ValidationError(str(key), "a proposal may only replace components") for key in patch if key not in COMPONENTS]
    if errors:
        return None, errors
    errors = validate(_merge(data, patch))
    if not errors:
        errors = [e for e in _widens(data, patch) if e.path.split(".")[0].split("[")[0] not in allow_widen]
    return (None, errors) if errors else (patch, [])


# Confinement order, narrowest first. A proposal may keep or narrow each; never widen.
_ORDER = {"tier": ("read_only", "workspace_write", "full"), "network": ("none", "allowlist", "open"),
          "approval": ("always", "on_request", "never")}


def _widens(data: dict, patch: dict) -> list[ValidationError]:
    """Errors naming each way the patch widens the input's posture (its base's components where it omits them):
    the sandbox, and tools, MCP servers, hooks and subagent tools. A patch may keep or
    narrow posture; it may never widen it."""
    from ritma.build import _with_base
    full, errors = _with_base(data)
    if errors:  # pragma: no cover - the input was validated
        return errors
    out: list[ValidationError] = []

    def wider(path, what):
        out.append(ValidationError(path, f"{what}: wider than the input; a proposal may not widen posture"))

    if "sandbox" in patch:
        current, proposed = full["sandbox"], patch["sandbox"]
        for key, order in _ORDER.items():
            if order.index(proposed[key]) > order.index(current[key]):
                wider(f"sandbox.{key}", f"{proposed[key]} after the input's {current[key]}")
        if current["network"] == "allowlist" and proposed["network"] == "allowlist":
            extra = sorted(set(proposed.get("hosts", [])) - set(current.get("hosts", [])))
            if extra:
                wider("sandbox.hosts", f"adds {', '.join(extra)}")
        for scope, paths in (current.get("fs") or {}).items():
            new = (proposed.get("fs") or {}).get(scope)
            if new is None:
                wider("sandbox.fs", f"drops the {scope} scope, which unscopes it")
            elif set(new) - set(paths):
                wider("sandbox.fs", f"{scope} adds {', '.join(sorted(set(new) - set(paths)))}")
    have_ids = {t["id"] for t in full["tools"] if "id" in t}
    have_mcp = {t["mcp"] for t in full["tools"] if "mcp" in t}
    if "tools" in patch:
        ids = {t["id"] for t in patch["tools"] if "id" in t} - have_ids
        mcp = {t["mcp"] for t in patch["tools"] if "mcp" in t} - have_mcp
        if ids:
            wider("tools", f"adds {', '.join(sorted(ids))}")
        if mcp:
            wider("tools", f"adds MCP server {', '.join(sorted(mcp))}")
    if "hooks" in patch:
        key = lambda h: (h["on"], h.get("tool", "*"), h["action"])  # noqa: E731
        before = {key(h) for h in full["hooks"]}
        after = {key(h) for h in patch["hooks"]}
        for on, tool, action in sorted(after - before):
            if action == "allow":
                wider("hooks", f"adds an allow hook ({on} {tool})")
        for on, tool, action in sorted(before - after):
            # Dropping a deny or ask widens, unless the patch still denies that tool.
            if on == "pre_tool" and action in ("deny", "ask") and (on, tool, "deny") not in after:
                wider("hooks", f"drops the {on} {action} hook on {tool}")
    if "subagents" in patch:
        old = {a["name"]: a for a in full["subagents"]}
        for i, agent in enumerate(patch["subagents"]):
            if agent["provider"] != "fresh" and old.get(agent["name"], {}).get("provider") != agent["provider"]:
                wider(f"subagents[{i}]", f"adds a {agent['provider']} subagent {agent['name']}")
            limit = set(old[agent["name"]].get("tools", have_ids)) if agent["name"] in old else have_ids
            extra = set(agent.get("tools", have_ids if agent["name"] not in old else limit)) - limit
            if extra:
                wider(f"subagents[{i}]", f"{agent['name']} gets {', '.join(sorted(extra))}")
    return out


def _target(data: dict, target: str | None) -> str:
    """The build target: given, or the one whose bases include the manifest's base."""
    from ritma.build import TARGET_BASES
    if target:
        return target
    return next((t for t, bases in TARGET_BASES.items() if data.get("base") in bases), "claude-code")


def _probe(data: dict, tasks: list, mode: str, judge: str, target: str = "claude-code") -> dict[str, bool]:
    """{task id: passed}, on the fixture runtime."""
    passed = {}
    for task in tasks:
        output = fixtures.record(data, task["input"], mode, target)["output"]
        passed[task["id"]] = task["expected"] in output if judge == "contains" else output == task["expected"]
    return passed


def _delta(before: dict[str, bool], after: dict[str, bool]) -> tuple[list[str], list[str]]:
    """(tasks lost, tasks gained)."""
    return [t for t in before if before[t] and not after[t]], [t for t in before if after[t] and not before[t]]


def _score(passed: dict[str, bool]) -> float:
    return sum(passed.values()) / len(passed)


def improve(text: str, tasks, proposals: list[tuple[str, str | None]], *, k: int = 8,
            mode: str = "echo-visible", judge: str = "contains", library: list[dict] = (),
            target: str | None = None, probe=None, tasks_sha256: str | None = None,
            allow_widen=(), strict_ids=frozenset()) -> dict:
    """The result for a manifest's text. ``proposals`` is (id, text), or (id, None) for an unreadable one.

    ``library`` is the rows read back from the improvement library. A patch it already rejected on
    the same manifest bytes, tasks, mode and judge is not probed again (a probe can be a model call).

    ``probe`` is the real probe (``bench.Probe``): called with a manifest and a label, it returns
    {task id: passed}. Then ``tasks`` is ignored, mode and judge are ``bench`` and ``check``, and
    ``tasks_sha256`` names the task set. A probe it refuses for the spend cap (``bench.OverBudget``)
    leaves that proposal ``skipped``; the input's own probe must run, or the whole run is refused.
    """
    from ritma.bench import OverBudget
    if k < 1:
        raise ValueError("--k must be at least 1")
    data, errors = load(text)
    if not errors:
        errors = validate(data)
    if errors:
        raise ValueError("; ".join(map(str, errors)))
    target = _target(data, target)
    if probe is None:
        if judge not in JUDGES:
            raise ValueError(f"judge must be one of {', '.join(JUDGES)}")
        fixtures.check_tasks(tasks)
        tasks_sha256 = fixtures.digest(tasks)
        run = lambda manifest, label: _probe(manifest, tasks, mode, judge, target)  # noqa: E731
    else:
        if target != probe.target or not tasks_sha256:
            raise ValueError(f"--probe bench: probes {probe.target} on a named task set; this manifest builds for {target}")
        mode, judge, run = "bench", "check", probe
    cache: dict[str, dict[str, bool]] = {}
    expected_tasks: set[str] = set()

    def probed(patch: dict, label: str) -> dict[str, bool]:
        # The same patch is probed once per run: composing a lone proposal reuses its own probe.
        key = fixtures.digest(patch)
        if key not in cache:
            result = run(_merge(data, patch), label)
            # Only the input is probed with an empty patch; it defines the task set.
            if not patch and (not isinstance(result, dict) or not result or any(
                    not isinstance(task, str) or not task or type(passed) is not bool
                    for task, passed in result.items())):
                raise ValueError("baseline must be a nonempty mapping of task IDs to booleans")
            if patch and (not isinstance(result, dict) or any(
                    type(passed) is not bool for passed in result.values())):
                raise ValueError("probe result must be a mapping of task IDs to booleans")
            missing = expected_tasks.difference(result)
            if missing:
                raise ValueError(f"probe missing task results: {', '.join(sorted(missing))}")
            extra = set(result).difference(expected_tasks) if expected_tasks else set()
            if extra:
                raise ValueError(f"probe unexpected task results: {', '.join(sorted(map(str, extra)))}")
            cache[key] = result
        return cache[key]

    input_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    known = {row["patch_sha256"]: row["result_sha256"] for row in library
             if row.get("kind") == "proposal" and row.get("status") == "rejected"
             and (row.get("input_sha256"), row.get("tasks_sha256"), row.get("mode"), row.get("judge"))
             == (input_sha256, tasks_sha256, mode, judge) and "patch_sha256" in row}
    try:
        baseline = probed({}, "input")
        expected_tasks.update(baseline)
    except (OverBudget, ValueError) as exc:
        raise ValueError(f"the input's own probe: {exc}") from exc

    rows: list[dict] = []
    eligible: list[tuple[int, str, dict]] = []
    count = 0
    for pid, body in sorted(proposals, key=lambda item: item[0]):
        if body is None:
            rows.append({"id": pid, "status": "refused", "reason": "not a readable regular file"})
            continue
        # --allow-widen is the user's, for their own proposal files; a model's proposal never gets it.
        patch, errors = _check_patch(data, body, () if pid in strict_ids else allow_widen)
        if errors:
            rows.append({"id": pid, "status": "refused", "reason": "; ".join(map(str, errors))})
            continue
        if fixtures.digest(patch) in known:
            rows.append({"id": pid, "status": "known-rejected", "patch_sha256": fixtures.digest(patch),
                         "reason": f"rejected on the same input and tasks by result {known[fixtures.digest(patch)]}"})
            continue
        if count >= k:
            rows.append({"id": pid, "status": "skipped", "reason": f"over --k {k}"})
            continue
        count += 1
        try:
            alone = probed(patch, pid)
        except OverBudget as exc:
            rows.append({"id": pid, "status": "skipped", "patch_sha256": fixtures.digest(patch), "reason": str(exc)})
            continue
        except ValueError as exc:
            rows.append({"id": pid, "status": "refused", "reason": str(exc)})
            continue
        lost, gained = _delta(baseline, alone)
        row = {"id": pid, "components": sorted(patch), "score": _score(alone), "lost": lost, "gained": gained,
               "patch": patch, "patch_sha256": fixtures.digest(patch),
               **({"tasks": dict(alone)} if probe is not None else {})}
        if lost or not gained:
            reason = f"loses {', '.join(lost)}" if lost else "gains no task"
            rows.append({**row, "status": "rejected", "reason": reason})
        else:
            rows.append({**row, "status": "eligible"})
            eligible.append((len(gained), pid, patch))

    # Compose: most gains first, then by id. A step must lose nothing and add something.
    composed: dict = {}
    current = baseline
    for _, pid, patch in sorted(eligible, key=lambda item: (-item[0], item[1])):
        step = {**composed, **patch}
        row = next(r for r in rows if r["id"] == pid)
        try:
            after = probed(step, f"compose-{pid}")
        except OverBudget as exc:
            row.update(status="skipped", reason=f"composing it: {exc}")
            continue
        except ValueError as exc:
            row.update(status="refused", reason=f"composing it: {exc}")
            continue
        lost, gained = _delta(current, after)
        if lost or not gained:
            row.update(status="dropped", reason=f"on the composed patch it loses {', '.join(lost)}" if lost else "adds no task to the composed patch")
        else:
            row["status"] = "composed"
            composed, current = step, after

    real = {} if probe is None else {"spent_usd": round(probe.spent, 6), "max_total_usd": probe.max_total_usd,
                                     **({"max_runs": probe.max_runs} if probe.max_runs is not None else {}),
                                     "logs": str(probe.logs), "probes": probe.probes}
    return _sealed({
        "version": VERSION, "runtime": "ritma-fixture" if probe is None else probe.target,
        "model_calls": 0 if probe is None else probe.calls, **real, "mode": mode, "judge": judge,
        "target": target,
        "input_sha256": input_sha256,
        "tasks_sha256": tasks_sha256,
        "patch": composed or None,
        "score": {"input": _score(baseline), "patched": _score(current)},
        "table": [{"id": t, "input": baseline[t], "patched": current[t]} for t in baseline],
        "proposals": rows,
    })


class _Ledger:
    """The proposer's spend. On claude-code it is the probe's own spend (one cap for both); on a target that
    reports no cost the probes are bounded by --max-runs and the cap bounds the proposer's calls alone."""

    def __init__(self, probe, cap: float):
        self.probe, self.cap, self._own = probe, cap, 0.0

    @property
    def spent(self) -> float:
        return self._own + (self.probe.spent if self.probe.max_total_usd is not None else 0.0)

    def charge(self, usd: float) -> None:
        if self.probe.max_total_usd is not None:
            self.probe.spent += usd
        else:
            self._own += usd


def improve_rounds(text: str, *, probe, proposer, rounds: int, k: int, tasks: list[dict], task_root,
                   tasks_sha256: str, library: list[dict] = (), extra: list[tuple[str, str | None]] = (),
                   allow_widen=()) -> dict:
    """``--propose model``: per round the model proposes from the allowlisted context (the earlier rounds'
    pass/fail vectors), ``improve`` probes and composes, and the next round starts from the composed manifest.
    Stops after ``rounds``, at a round that composes nothing, or when the cap refuses the next call. One
    sealed result: the input is the original manifest, the patch the patches composed over all rounds."""
    from ritma import proposer as prop
    from ritma.bench import OverBudget
    if rounds < 1:
        raise ValueError("--rounds must be at least 1")
    data, errors = load(text)
    if errors:
        raise ValueError("; ".join(map(str, errors)))
    if not proposer.affordable(probe.worst_usd(data)):
        raise ValueError(f"--max-total-usd {proposer.ledger.cap}: one proposer call (${prop.MAX_USD}) plus one probe "
                         f"(${probe.worst_usd(data):.4f}) does not fit, so no model is called")
    if probe.max_runs is not None and probe.max_runs < len(tasks):
        raise ValueError(f"--max-runs {probe.max_runs}: fewer than one probe of {len(tasks)} tasks, so no model is called")
    input_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    rejected = [row["patch"] for row in library if row.get("kind") == "proposal" and row.get("status") == "rejected"
                and row.get("input_sha256") == input_sha256 and isinstance(row.get("patch"), dict)]
    composed: dict = {}
    current_text, history, rows, summaries, first, last = text, [], [], [], None, None
    for r in range(1, rounds + 1):
        current = _merge(data, composed)
        try:
            baseline = probe(current, f"round-{r}-input")
        except OverBudget as exc:
            if first is None:
                raise ValueError(f"the input's own probe: {exc}") from exc
            summaries.append({"round": r, "stopped": str(exc)})
            break
        if not history:
            history.append({"round": 0, "patch": {}, "passed": sum(baseline.values()), "total": len(baseline),
                            "tasks": baseline})
        ctx = prop.context(current_text, tasks, history, rejected, k)
        body = prop.guard(ctx, prop.grader_sources(Path(task_root), tasks, [probe.logs]))
        try:
            proposals = proposer(body, k, r, probe.worst_usd(current))
        except OverBudget as exc:
            summaries.append({"round": r, "stopped": str(exc)})
            break
        except ValueError as exc:  # the proposer's run itself was refused (tools offered); nothing it said is probed
            summaries.append({"round": r, "stopped": str(exc)})
            break
        strict = {pid for pid, _ in proposals}  # the model's: never widened, whatever --allow-widen says
        if r == 1:
            proposals = list(extra) + proposals
        result = improve(current_text, None, proposals, k=k, library=library, probe=probe, tasks_sha256=tasks_sha256,
                         allow_widen=allow_widen, strict_ids=strict)
        first = first or result
        last = result
        round_sha = result["input_sha256"]
        for row in result["proposals"]:
            rows.append({**row, "round": r, **({"input_sha256": round_sha} if r > 1 else {})})
            if "tasks" in row:
                history.append({"round": r, "patch": row["patch"], "passed": sum(row["tasks"].values()),
                                "total": len(row["tasks"]), "tasks": row["tasks"]})
        summaries.append({"round": r, "proposed": len(proposals), "patch": result["patch"],
                          "score": result["score"]})
        if not result["patch"]:
            break
        composed = {**composed, **result["patch"]}
        current_text = yaml.safe_dump(_merge(data, composed), sort_keys=False, allow_unicode=True)
    if first is None:
        raise ValueError("no round ran: " + "; ".join(s.get("stopped", "") for s in summaries))
    final = probe(_merge(data, composed), "final") if composed else first_baseline(first)
    start = {t["id"]: t["input"] for t in first["table"]}
    return _sealed({
        "version": VERSION, "runtime": probe.target, "model_calls": probe.calls + proposer.calls,
        "spent_usd": round(proposer.ledger.spent, 6), "max_total_usd": proposer.ledger.cap,
        **({"max_runs": probe.max_runs} if probe.max_runs is not None else {}),
        "logs": str(probe.logs), "probes": probe.probes, "mode": "bench", "judge": "check", "target": probe.target,
        "input_sha256": input_sha256, "tasks_sha256": tasks_sha256, "patch": composed or None,
        "score": {"input": _score(start), "patched": _score(final)},
        "table": [{"id": t, "input": start[t], "patched": final[t]} for t in start],
        "proposals": rows, "rounds": summaries,
        "proposer": {"model": prop.MODEL, "calls": proposer.calls, "runs": proposer.runs,
                     "one_sample": "each probe is one sample of a model; a second bench run should confirm the patch"},
    })


def first_baseline(result: dict) -> dict[str, bool]:
    return {t["id"]: t["input"] for t in result["table"]}


def _sealed(body: dict) -> dict:
    return {**body, "result_sha256": fixtures.digest(body)}


def propose(kind: str, text: str) -> list[tuple[str, str]]:
    """Model-free proposals, as YAML text so they take the same checks as proposal files.

    ``tools``: from the manifest's effective tool list (its base's when the patch omits it), add each
    vetted registry tool it lacks, and drop each tool it has. Deterministic; bounded later by --k.
    """
    if kind not in PROPOSERS:
        raise ValueError(f"--propose {kind}: known proposers: {', '.join(PROPOSERS)}")
    if kind == "model":
        raise ValueError("--propose model: proposes per round with --probe bench (improve_rounds), not up front")
    full, errors = resolve(text)
    if errors:
        raise ValueError("; ".join(map(str, errors)))
    current = full["tools"]
    have = [t["id"] for t in current if "id" in t]
    pairs = [(f"gen-add-tool-{tool}", current + [{"id": tool}]) for tool in sorted(registry().tools - set(have))]
    pairs += [(f"gen-drop-tool-{tool}", [t for t in current if t.get("id") != tool]) for tool in have]
    return [(pid, yaml.safe_dump({"tools": tools}, sort_keys=False)) for pid, tools in pairs]


def read_proposals(directory: str) -> list[tuple[str, str | None]]:
    """(file name, text) per entry; a symlink, a non-file or an oversized file is never read."""
    entries = []
    for path in sorted(Path(directory).iterdir()):
        body = None
        try:
            if not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_PROPOSAL_BYTES:
                body = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            body = None
        entries.append((path.name, body))
    return entries


def append_library(path: str | Path, rows: list[dict]) -> None:
    path = Path(path)
    private_dirs(path.parent)   # a new .ritma is 0700 and a new library 0600; an existing one keeps its mode
    body = "".join(json.dumps({"at": int(time.time()), **row}, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    with open_private(path, "a", append=True, encoding="utf-8") as stream:   # no link, no FIFO
        stream.write(body)


def _linked_or_special(path: str | Path) -> bool:
    """True for a link (even a dangling one), a hard-linked file, or a FIFO, socket or device at path; False for a
    regular file with one link, a folder or nothing. A folder is left to read_library, whose refusal ("Is a
    directory") is stored as before."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISREG(info.st_mode):
        return info.st_nlink != 1
    return not stat.S_ISDIR(info.st_mode)


def check_library(path: str | Path) -> None:
    """Refuse a library that is a link or a special file before any paid step.

    append_library refuses it too (open_private), but only when the result is recorded, after improve has paid for
    its probes. A library that does not exist yet is fine: append_library creates it 0600."""
    if _linked_or_special(path):
        raise ValueError("--library: the library must be a regular file, not a link (symbolic or hard) or a special file")


def _read_regular(path: str | Path) -> str:
    """The text of a regular file at path (a link is followed). A FIFO, socket or device is refused at once, never
    waited on: the open is O_NONBLOCK and the type is checked on the opened fd. A folder
    raises IsADirectoryError, as Path.read_text did, so the stored refusal ("Is a directory") is unchanged."""
    nonblock = getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, os.O_RDONLY | nonblock | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    try:
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "the library must be a regular file", str(path))
        if nonblock:
            os.set_blocking(fd, True)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read()
    finally:
        os.close(fd)
    return data.decode("utf-8")


def read_library(path: str | Path) -> list[dict]:
    rows = []
    for number, line in enumerate(_read_regular(path).splitlines(), 1):
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"line {number}: not a library row") from exc
        if not isinstance(row, dict) or not isinstance(row.get("kind"), str):
            raise ValueError(f"line {number}: not a library row")
        # The fields improve and improve-accept look rows up by: a proposal row names the run that
        # judged it, and every digest is text. A row that breaks this is refused here, readably, not mid-lookup.
        if row["kind"] == "proposal" and not isinstance(row.get("result_sha256"), str):
            raise ValueError(f"line {number}: a proposal row without its result_sha256")
        for field in ("result_sha256", "input_sha256", "tasks_sha256", "patch_sha256"):
            if field in row and row[field] is not None and not isinstance(row[field], str):
                raise ValueError(f"line {number}: {field} is not a digest")
        rows.append(row)
    return rows


def _lessons(result: dict) -> list[dict]:
    run = {"kind": "run", "input_sha256": result["input_sha256"], "tasks_sha256": result["tasks_sha256"],
           "result_sha256": result["result_sha256"],
           "patch_sha256": fixtures.digest(result["patch"]) if result["patch"] else None, "score": result["score"], "model_calls": result["model_calls"],
           **({"spent_usd": result["spent_usd"]} if "spent_usd" in result else {})}
    rows = [run]
    for row in result["proposals"]:
        keep = {k: v for k, v in row.items() if row["status"] != "refused" or k in ("id", "status", "reason")}
        rows.append({"kind": "proposal", "result_sha256": result["result_sha256"], "input_sha256": result["input_sha256"],
                     "tasks_sha256": result["tasks_sha256"], "mode": result["mode"], "judge": result["judge"], **keep})
    return rows


def accept(path: str, result, library: list[dict]) -> dict:
    """Apply a result's patch to the exact manifest it was made for, atomically. Raises ValueError otherwise.

    The seal (result_sha256) shows the file was not damaged, not who wrote it: anyone can recompute it.
    So the result must also match a run row that improve wrote to this library, patch digest included.
    The library is the trust anchor; protect it like the manifest.
    """
    if not isinstance(result, dict) or "result_sha256" not in result:
        raise ValueError("not an improve result")
    body = {k: v for k, v in result.items() if k != "result_sha256"}
    if fixtures.digest(body) != result["result_sha256"]:
        raise ValueError("result_sha256: the result was changed after improve wrote it")
    if not result.get("patch"):
        raise ValueError("patch: this result has no patch to accept")
    if not any(row.get("kind") == "run" and row.get("result_sha256") == result["result_sha256"]
               and row.get("input_sha256") == result.get("input_sha256")
               and row.get("patch_sha256") == fixtures.digest(result["patch"]) for row in library):
        raise ValueError("result_sha256: no improve run in the library produced this result and patch; run improve again")
    text = Path(path).read_text(encoding="utf-8")
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != result.get("input_sha256"):
        raise ValueError("input_sha256: the manifest changed since improve ran; run improve again")
    data, errors = load(text)
    if errors:
        raise ValueError("; ".join(map(str, errors)))
    merged = _merge(data, result["patch"])
    errors = validate(merged) + [ValidationError(str(key), "a patch may only replace components")
                                 for key in result["patch"] if key not in COMPONENTS]
    if errors:
        raise ValueError("; ".join(map(str, errors)))
    target = Path(path)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(yaml.safe_dump(merged, sort_keys=False, allow_unicode=True))
        os.chmod(name, target.stat().st_mode & 0o777)
        os.replace(name, target)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return {"input_sha256": result["input_sha256"], "result_sha256": result["result_sha256"],
            "components": sorted(result["patch"])}


def _unmetered() -> frozenset:
    from ritma.bench import UNMETERED
    return UNMETERED


def _print_table(result: dict) -> None:
    for row in result["table"]:
        print(f"{row['id']}: input {'pass' if row['input'] else 'fail'}, patched {'pass' if row['patched'] else 'fail'}", file=sys.stderr)
    for row in result["proposals"]:
        print(f"proposal {row['id']}: {row['status']}" + (f" ({row['reason']})" if row.get("reason") else ""), file=sys.stderr)
    how = ("fixture runtime, 0 model calls" if result["runtime"] == "ritma-fixture" else
           f"{result['runtime']}, {result['model_calls']} model calls, spent ${result['spent_usd']:.4f}"
           + (" (reported no cost)" if result["runtime"] in _unmetered() else ""))
    print(f"score: input {result['score']['input']:.3f}, patched {result['score']['patched']:.3f} ({how})", file=sys.stderr)


def _spent(probe, proposer) -> dict:
    """What the real runs cost so far, as the result would show it: none without a probe."""
    if probe is None:
        return {}
    if proposer is not None:
        return {"runtime": probe.target, "model_calls": probe.calls + proposer.calls,
                "spent_usd": round(proposer.ledger.spent, 6)}
    return {"runtime": probe.target, "model_calls": probe.calls, "spent_usd": round(probe.spent, 6)}


def _refuse(args, kind: str, exc: Exception, spent: dict | None = None) -> int:
    print(f"{args.command}: {exc}", file=sys.stderr)
    # A refusal after real runs keeps what they cost: a probe that launched a task and then could
    # not start the next one still made that call, and its charge counts.
    spent = spent or {}
    if spent:
        print(f"{args.command}: before the refusal: {spent['runtime']}, {spent['model_calls']} model calls, "
              f"spent ${spent['spent_usd']:.4f}", file=sys.stderr)
    # A corrupt library must remain intact, not acquire another unreadable row. Keep
    # that refusal in the independent run store, which already has a public reader.
    try:
        # A link or a special file is never read and never appended to: the row would land in another file or block.
        # Its refusal goes to the run store, as a damaged library's does, and nothing else is printed after it.
        # The check sits inside the try, so a library lstat cannot look at (a 0600 folder
        # above it, a name over NAME_MAX, a file where a folder should be) is a stored refusal too, never a
        # traceback.
        if _linked_or_special(args.library):
            return _store_library_refusal(args, "is not a regular file (a link, symbolic or hard, or a special file)")
        if Path(args.library).exists():
            read_library(args.library)
    except (OSError, UnicodeError, ValueError, RecursionError) as damage:
        # The stored refusal names the cause (`line 2: not a library row`), as the printed error does.
        # An OSError's str() names the --library path; store only the OS reason.
        cause = (damage.strerror or type(damage).__name__) if isinstance(damage, OSError) else damage
        return _store_library_refusal(args, f"is unreadable ({cause})")
    try:
        append_library(args.library, [{"kind": kind, "manifest": str(args.file), "reason": str(exc), **spent}])
    except OSError as log_error:
        print(f"{args.command}: cannot write the library: {log_error}", file=sys.stderr)
    return 1


def _store_library_refusal(args, what: str) -> int:
    from ritma import runs
    recovery = (f"improve library {what}; preserve it and retry with --library pointing to "
                "a new file; existing results still require their original library")
    print(recovery, file=sys.stderr)
    try:
        run_id = runs.refuse(runs.HOME, {"operation": args.command}, field="improve.library", reason=recovery)
    except (OSError, ValueError):
        print("improve: cannot record the library refusal in the run store", file=sys.stderr)
    else:
        print(f"read refusal: ritma runs show {run_id} --json", file=sys.stderr)
    return 1


def command(args) -> int:
    failures = (OSError, UnicodeError, ValueError, RecursionError)
    if args.command == "improve-library":
        if args.library is not None and args.library_option is not None:
            print("improve-library: give the library once, as FILE or --library FILE", file=sys.stderr)
            return 2
        # `is not None`, not `or`: an empty FILE is a usage error, never the default library.
        library = args.library_option if args.library_option is not None else args.library
        if library == "":
            print("improve-library: the library FILE is empty", file=sys.stderr)
            return 2
        args.library = LIBRARY if library is None else library
        try:
            rows = read_library(args.library)
        except failures as exc:
            print(f"{args.command}: {exc}", file=sys.stderr)
            return 1
        for row in rows:
            print(json.dumps(row, ensure_ascii=False, sort_keys=True))
        return 0
    if args.command == "improve-accept":
        try:
            check_library(args.library)
            library = read_library(args.library) if Path(args.library).exists() else []
            row = accept(args.file, fixtures.read_json(args.result), library)
            append_library(args.library, [{"kind": "accept", "manifest": str(args.file), **row}])
        except failures as exc:
            return _refuse(args, "accept-refused", exc)
        print(f"OK {args.file}: replaced {', '.join(row['components'])}")
        return 0
    probe = proposer = None
    try:
        text = Path(args.file).read_text(encoding="utf-8")
        # A damaged library refuses the run: its lessons are never silently ignored.
        check_library(args.library)   # before the library is read and before any paid step
        library = read_library(args.library) if Path(args.library).exists() else []
        if not args.proposals and not args.propose:
            raise ValueError("give --proposals DIR, --propose KIND, or both")
        candidates = read_proposals(args.proposals) if args.proposals else []
        model = "model" in (args.propose or [])
        for kind in args.propose or []:
            if kind != "model":
                candidates += propose(kind, text)
        if model and args.probe != "bench":
            raise ValueError("--propose model: needs --probe bench (a model proposer is measured by real probes)")
        if args.probe == "bench":
            from ritma import bench
            from ritma.runtimes import runtime
            data, errors = load(text)
            target = args.target or (_target(data, None) if not errors and isinstance(data, dict) else "claude-code")
            if target not in bench.UNMETERED and args.max_total_usd is None:
                raise ValueError("--max-total-usd: required with --probe bench, which calls a model per task")
            if target in bench.UNMETERED and not model and args.max_total_usd is not None:
                raise ValueError(f"--max-total-usd: {target} reports no cost, so it cannot bound the probe; use --max-runs")
            if model and args.max_total_usd is None:
                raise ValueError("--max-total-usd: required with --propose model, which calls a model per round")
            rt = runtime(target)
            # On a target that reports no cost the cap bounds the proposer alone; its probes take --max-runs.
            probe_cap = None if target in bench.UNMETERED else args.max_total_usd
            probe = bench.Probe(args.tasks, max_total_usd=probe_cap, max_runs=args.max_runs, logs=args.logs,
                                claude=args.claude or os.environ.get(rt.env) or rt.binary, target=target)
            if model:
                from ritma.proposer import Proposer
                root, tasks = bench.load_tasks(args.tasks)
                proposer = Proposer(os.environ.get("RITMA_PROPOSER_CLAUDE") or "claude", probe.logs, bench.child_env(),
                                    _Ledger(probe, args.max_total_usd))
                result = improve_rounds(text, probe=probe, proposer=proposer, rounds=args.rounds, k=args.k,
                                        tasks=tasks, task_root=root, tasks_sha256=bench.tasks_digest(args.tasks),
                                        library=library, extra=candidates, allow_widen=tuple(args.allow_widen or ()))
            else:
                result = improve(text, None, candidates, k=args.k, library=library, target=args.target,
                                 probe=probe, tasks_sha256=bench.tasks_digest(args.tasks),
                                 allow_widen=tuple(args.allow_widen or ()))
        else:
            result = improve(text, fixtures.read_json(args.tasks), candidates,
                             k=args.k, mode=args.mode, judge=args.judge, library=library, target=args.target,
                             allow_widen=tuple(args.allow_widen or ()))
        # The library comes first: a result nobody can trace back is never handed out.
        append_library(args.library, _lessons(result))
        body = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        if args.output:
            Path(args.output).write_text(body, encoding="utf-8")
    except failures as exc:
        return _refuse(args, "run-refused", exc, _spent(probe, proposer))
    _print_table(result)
    if not args.output:
        sys.stdout.write(body)
    return 0
