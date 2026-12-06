"""``lodge-mutation-gate gate`` and ``lodge-mutation-gate mutate``.

Results, including the closing summary, go to stdout in the order they happen,
so a log never shows the verdict above the lines it is about. Only a run that
could not start (bad configuration, git failing, a usage error) writes to
stderr.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from lodge_mutation_gate.config import ConfigError, load_config, positive_int, positive_number
from lodge_mutation_gate.gate import GitError, git, run_gate
from lodge_mutation_gate.mutate import (
    Mutant,
    MutationError,
    Verdict,
    candidate_lines,
    mutate_lines,
)

PROG = "lodge-mutation-gate"
LABELS = {
    Verdict.KILLED: "killed  ",
    Verdict.SURVIVED: "SURVIVED",
    Verdict.ERROR: "ERROR   ",
    Verdict.TIMEOUT: "TIMEOUT ",
    Verdict.INVALID: "INVALID ",
}


def _say(message: str = "") -> None:
    print(message, flush=True)


def _repo_root() -> Path:
    return Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())


def _gate(args: argparse.Namespace) -> int:
    root = _repo_root()
    config = load_config(root, args.config)
    report = run_gate(config, args.base, max_mutants=args.max, timeout=args.timeout)
    for entry in report.killed:
        _say(f"  {LABELS[Verdict.KILLED]} {entry}")
    for entry in report.survived:
        _say(f"  {LABELS[Verdict.SURVIVED]} {entry}")
    for entry in report.unrunnable:
        _say(f"  unproven {entry}")
    for note in report.notes:
        _say(f"  note     {note}")
    if report.checked == 0:
        _say("no newly added guard lines to mutate")
        return 0
    if report.unrunnable:
        _say(
            f"\n{len(report.unrunnable)} newly added guard line(s) could not be checked, "
            "so their coverage is unproven."
        )
    if report.survived:
        _say(
            f"\n{len(report.survived)} newly added guard line(s) are not covered. "
            "Neutralising them fails no test. Add a test at the call site, or mark "
            f"the line `{config.opt_out}` to say so deliberately."
        )
    if not report.unrunnable and not report.survived:
        _say(f"\nall {report.checked} newly added guard line(s) are covered")
    return report.exit_code


def _mutate(args: argparse.Namespace) -> int:
    target: Path = args.file
    if not target.is_file():
        raise MutationError(f"no such file: {target}")
    lines = (
        [args.line]
        if args.line is not None
        else candidate_lines(target, target.read_bytes(), contains=args.contains)
    )
    if not lines:
        raise MutationError("no lines matched, nothing to mutate")
    if len(lines) > args.max:
        _say(f"{len(lines)} candidates, limiting to the first {args.max} (raise with --max)")
        lines = lines[: args.max]
    _say("baseline: running the suite unmutated, then once per mutant")
    mutants = mutate_lines(
        target.resolve(),
        lines,
        command=args.test,
        cwd=args.cwd,
        allow_dirty=args.force,
        timeout=args.timeout,
        check=args.check,
    )
    for mutant in mutants:
        _say(f"  {LABELS[mutant.verdict]} line {mutant.line}: {mutant.text[:90]}")
        if not mutant.verdict.proven:
            _say(f"           {mutant.detail}")
    return _mutate_summary(mutants)


def _mutate_summary(mutants: list[Mutant]) -> int:
    survivors = sum(m.verdict is Verdict.SURVIVED for m in mutants)
    unproven = sum(not m.verdict.proven for m in mutants)
    if survivors:
        _say(f"\n{survivors} mutant(s) survived. Nothing covers these lines.")
        return 1
    if unproven:
        _say(f"\n{unproven} mutant(s) could not be checked, so their coverage is unproven.")
        return 2
    _say("\nevery mutant was killed")
    return 0


def _seconds_flag(raw: str) -> float:
    try:
        return positive_number(float(raw))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive number of seconds") from None


def _count_flag(raw: str) -> int:
    try:
        return positive_int(int(raw))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a positive integer") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Check that the guard lines a change adds are actually covered by tests.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    timeout_help = "seconds per test run (default: 5x the unmutated run, at least 60)"

    gate = sub.add_parser("gate", help="mutate the guard lines added since --base")
    gate.add_argument("--base", default="origin/main")
    gate.add_argument("--max", type=_count_flag, default=None, help="cap total mutants")
    gate.add_argument("--config", type=Path, default=None, help="default: pyproject.toml")
    gate.add_argument("--timeout", type=_seconds_flag, default=None, help=timeout_help)
    gate.set_defaults(handler=_gate)

    mutate = sub.add_parser("mutate", help="neutralise lines of one file and run a test command")
    mutate.add_argument("--file", required=True, type=Path)
    mutate.add_argument("--test", required=True, help="command that runs the covering tests")
    mutate.add_argument("--cwd", type=Path, default=Path("."), help="directory to run --test in")
    mutate.add_argument("--contains", help="only mutate lines containing this text")
    mutate.add_argument("--line", type=_count_flag, help="only mutate this 1-indexed line")
    mutate.add_argument(
        "--max", type=_count_flag, default=10, help="stop after this many candidates"
    )
    mutate.add_argument("--timeout", type=_seconds_flag, default=None, help=timeout_help)
    mutate.add_argument(
        "--check", help="command that must pass on each mutant before its tests run ({file})"
    )
    mutate.add_argument(
        "--force", action="store_true", help="mutate even when the file has uncommitted changes"
    )
    mutate.set_defaults(handler=_mutate)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except (ConfigError, GitError, MutationError) as exc:
        sys.stdout.flush()
        print(f"{PROG}: {exc}", file=sys.stderr, flush=True)
        return 2
