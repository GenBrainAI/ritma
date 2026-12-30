"""The `ritma` command line."""

from __future__ import annotations

import argparse
import json
import math
import sys
from importlib import metadata

import yaml

from ritma import bench, fixtures, improve, replay
from ritma.build import TARGETS, build
from ritma.resolve import resolve
from ritma.loader import MAX_BYTES, load
from ritma.schema import validate
from ritma.source import verify_source


def _read(path: str) -> str | None:
    try:
        with open(path, "rb") as fh:  # never more than the limit plus one byte; load() refuses the excess
            raw = fh.read(MAX_BYTES + 1)
        # Past the limit the cut may split a character; the size error is what the user must see.
        return raw.decode("utf-8", errors="replace" if len(raw) > MAX_BYTES else "strict")
    except OSError as exc:
        print(f"{path}: cannot read: {exc.strerror}", file=sys.stderr)
        return None
    except UnicodeError:
        print(f"{path}: cannot read: not UTF-8", file=sys.stderr)
        return None


def _cmd_validate(path: str) -> int:
    text = _read(path)
    if text is None:
        return 2
    data, errors = load(text)
    if not errors:
        errors = validate(data)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    print(f"OK {data['name']}")
    return 0


def _cmd_build(path: str, target: str, out: str | None) -> int:
    text = _read(path)
    if text is None:
        return 2
    data, errors = load(text)
    config = None
    if not errors:
        config, errors = build(data, target)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    body = json.dumps(config, indent=2) + "\n"
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(body)
        print(f"OK {config['name']} -> {out}")
    else:
        sys.stdout.write(body)
    return 0


def _cmd_resolve(path: str) -> int:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read(MAX_BYTES + 1)
    except (OSError, UnicodeError) as exc:
        print(f"{path}: cannot read: {exc}", file=sys.stderr)
        return 2
    data, errors = resolve(text)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    print(yaml.safe_dump(data, sort_keys=False), end="")
    return 0


def _cmd_runs(args) -> int:
    """The run store's one reader. With --json, a read error is printed as data (exit 1) for APU."""
    from ritma import runs
    home = args.home or runs.HOME
    if args.runs_command == "list":
        rows = runs.list_runs(home)
        failed = any("error" in row for row in rows)
        if args.json:
            print(json.dumps({"ritma_runs": runs.CONTRACT, "runs": rows}, indent=2, sort_keys=True))
        else:
            for row in rows:
                print(f"{row['run']} {row.get('status') or 'unreadable: ' + str(row['error']['file'] or '') + ' ' + row['error']['reason']}")
        return 1 if failed else 0
    try:
        record = runs.read(home, args.run)
    except runs.RunError as exc:
        if args.json:
            print(json.dumps(runs.error_body(args.run, exc), indent=2, sort_keys=True))
        print(f"runs show: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"ritma_runs": runs.CONTRACT, **record}, indent=2, sort_keys=True))
    else:
        print(f"{record['run']} {record['status']}")
        for key in ("exit_code", "end_reason", "refusal", "denials"):
            if record.get(key) is not None:
                print(f"  {key}: {json.dumps(record[key])}")
    return 0


def _version() -> str:
    """The installed package's version: pyproject.toml is its only source."""
    try:
        return metadata.version("ritma")
    except metadata.PackageNotFoundError:  # run from a source tree that was never installed
        return "unknown (package metadata not found; install ritma with pip)"


def usd_limit(text: str) -> float:
    """A USD limit flag: a finite amount above 0. nan and inf would pass every `spent > cap` test unbounded,
    so argparse refuses them, exit 2 naming the flag, before any task file or model call."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number of USD: {text!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"give a finite amount of USD above 0, got {text!r}")
    return value


def parser() -> argparse.ArgumentParser:
    """The command line. Tests read its subcommands, so every file command is in the depth check."""
    parser = argparse.ArgumentParser(prog="ritma", description="Ritma: a harness declared as a data-only YAML manifest")
    parser.add_argument("--version", action="version", version=f"ritma {_version()}")
    sub = parser.add_subparsers(dest="command", required=True)
    p_validate = sub.add_parser("validate", help="validate a harness manifest")
    p_validate.add_argument("file")
    p_build = sub.add_parser("build", help="compile a valid manifest into a runtime's run config (JSON)")
    p_build.add_argument("file")
    p_build.add_argument("--base", dest="target", choices=TARGETS, default="claude-code", help="the runtime to build for (v1: claude-code)")
    p_build.add_argument("-o", "--output", help="write the run config here instead of stdout")
    p_resolve = sub.add_parser("resolve", help="print a full manifest with inherited components")
    p_resolve.add_argument("file")
    p_runs = sub.add_parser("runs", help="read the run store: runs and refusals")
    p_runs.add_argument("--home", default=None, help="the Ritma home (default ~/.ritma)")
    runs_sub = p_runs.add_subparsers(dest="runs_command", required=True)
    p_list = runs_sub.add_parser("list", help="every run with its status")
    p_list.add_argument("--json", action="store_true")
    p_show = runs_sub.add_parser("show", help="one run's record")
    p_show.add_argument("run")
    p_show.add_argument("--json", action="store_true")
    p_record = sub.add_parser("fixture-record", help="record exact fixture input; no model calls")
    p_record.add_argument("file")
    p_record.add_argument("--input", required=True)
    p_record.add_argument("--mode", choices=fixtures.MODES, default="echo-user")
    p_replay = sub.add_parser("fixture-replay", help="check an offline fixture trace")
    p_replay.add_argument("trace")
    p_eval = sub.add_parser("fixture-evaluate", help="compare two manifests with an offline exact scorer")
    p_eval.add_argument("left")
    p_eval.add_argument("right")
    p_eval.add_argument("tasks")
    p_eval.add_argument("--mode", choices=fixtures.MODES, default="echo-visible")
    p_improve = sub.add_parser("improve", help="probe data-only proposals and return one patch; the manifest is not changed")
    p_improve.add_argument("file")
    p_improve.add_argument("--tasks", required=True)
    p_improve.add_argument("--proposals", help="a directory holding one YAML patch per file")
    p_improve.add_argument("--propose", action="append", choices=improve.PROPOSERS,
                           help="also generate model-free proposals (tools: add or drop each vetted registry tool)")
    p_improve.add_argument("--k", type=int, default=8, help="probe at most this many proposals")
    p_improve.add_argument("--mode", choices=fixtures.MODES, default="echo-visible")
    p_improve.add_argument("--judge", choices=improve.JUDGES, default="contains")
    p_improve.add_argument("--base", dest="target", choices=TARGETS, default=None,
                           help="the build target to probe (default: the one whose bases include the manifest's base)")
    p_improve.add_argument("--library", default=improve.LIBRARY)
    p_improve.add_argument("--probe", choices=("fixture", "bench"), default="fixture",
                           help="fixture: offline, 0 model calls (default); bench: the target's CLI on a bench task file")
    p_improve.add_argument("--max-total-usd", type=usd_limit, default=None,
                           help="--probe bench: launch no probe whose worst case would take total spend over this (required)")
    p_improve.add_argument("--allow-widen", action="append", choices=improve.WIDENABLE, default=None,
                           help="let your own proposal files widen this component (off by default; never a model's)")
    p_improve.add_argument("--rounds", type=int, default=2,
                           help="--propose model: rounds of propose, probe and compose (default 2)")
    p_improve.add_argument("--max-runs", type=int, default=None,
                           help="--probe bench: launch no probe that would take the number of runs over this "
                                "(required on codex and cursor, which report no cost)")
    p_improve.add_argument("--claude", "--bin", dest="claude", default=None,
                           help="--probe bench: the CLI binary (default $RITMA_CLAUDE, $RITMA_CODEX or $RITMA_CURSOR, else the target's CLI)")
    p_improve.add_argument("--logs", default=bench.LOGS, help="--probe bench: where each run's log is kept")
    p_improve.add_argument("-o", "--output", help="write the result here instead of stdout")
    p_accept = sub.add_parser("improve-accept", help="apply an improve result's patch to the manifest it was made for")
    p_accept.add_argument("file")
    p_accept.add_argument("result")
    p_accept.add_argument("--library", default=improve.LIBRARY)
    p_library = sub.add_parser("improve-library", help="print the improvement library, refusals included")
    # The library file, as on improve and improve-accept (`--library FILE`), or positionally; not both.
    p_library.add_argument("library", nargs="?", default=None)
    p_library.add_argument("--library", dest="library_option", metavar="FILE", default=None)
    p_bench = sub.add_parser("bench", help="run manifests on headless Claude Code against tasks judged by executable checks")
    p_bench.add_argument("manifests", nargs="+")
    p_bench.add_argument("--tasks", required=True, help="a YAML task file: fixture, prompt and check per task")
    p_bench.add_argument("-o", "--output", help="write the JSON result here")
    p_bench.add_argument("--target", choices=("claude-code", "codex", "cursor"), default="claude-code",
                         help="the build target and CLI to run: claude-code (claude -p), codex (codex exec) or cursor (cursor-agent -p)")
    p_bench.add_argument("--claude", "--bin", dest="claude", default=None,
                         help="the CLI binary (default $RITMA_CLAUDE, $RITMA_CODEX or $RITMA_CURSOR, else the target's CLI on PATH)")
    p_bench.add_argument("--logs", default=bench.LOGS, help="where each run's stream-json log and workspace are kept")
    p_bench.add_argument("--max-total-usd", type=usd_limit, default=None, help="launch a run only if total spend plus its declared budget stays within this")
    p_replay_bench = sub.add_parser("bench-replay", help="rebuild a bench run's model-visible inputs step by step and check them")
    p_replay_bench.add_argument("run", help="a run directory: argv.json, stream.jsonl and (from bench) replay.json")
    p_replay_bench.add_argument("--inputs", action="store_true", help="also print each step's rebuilt input")
    p_source = sub.add_parser("verify-source", help="check pinned source archive integrity without installing or executing it")
    p_source.add_argument("source")
    p_source.add_argument("archive")
    p_source.add_argument("--commit", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "runs":
        return _cmd_runs(args)
    if args.command == "verify-source":
        result, errors = verify_source(args.source, args.archive, args.commit)
        if errors:
            for error in errors:
                print(error, file=sys.stderr)
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.command == "bench":
        return bench.command(args)
    if args.command == "bench-replay":
        return replay.command(args)
    if args.command.startswith("improve"):
        return improve.command(args)
    if args.command.startswith("fixture-"):
        try:
            if args.command == "fixture-record":
                result = fixtures.record(fixtures.manifest(args.file), args.input, args.mode)
            elif args.command == "fixture-replay":
                result = fixtures.replay(fixtures.read_json(args.trace))
            else:
                result = fixtures.evaluate(fixtures.manifest(args.left), fixtures.manifest(args.right),
                                           fixtures.read_json(args.tasks), args.mode)
            print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
            return 0
        except (OSError, UnicodeError, ValueError, RecursionError) as exc:
            print(f"{args.command}: {exc}", file=sys.stderr)
            return 1
    if args.command == "validate":
        return _cmd_validate(args.file)
    if args.command == "resolve":
        return _cmd_resolve(args.file)
    if args.command == "build":
        return _cmd_build(args.file, args.target, args.output)
    return 2  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
