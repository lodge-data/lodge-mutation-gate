"""Mutate only the guard lines a change ADDS, and fail if any survives.

Only lines the change introduced are mutated, because those are the lines it is
claiming to have covered. Mutating unchanged lines would report pre-existing
gaps as though this change caused them, and it keeps the cost proportional to
the diff: a focused test run is seconds, so a dozen mutants is seconds or
minutes, not hours.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from lodge_mutation_gate.config import Config
from lodge_mutation_gate.mutate import (
    MutationError,
    Verdict,
    candidate_lines,
    mutate_lines,
)
from lodge_mutation_gate.mutations import source_lines
from lodge_mutation_gate.selection import build_test_command, select_tests

_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.M)


class GitError(RuntimeError):
    """git could not answer, so the gate cannot say what changed."""


def git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if completed.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {completed.stderr.strip()}")
    return completed.stdout


def changed_files(root: Path, base: str) -> list[str]:
    """Files changed between the merge base with ``base`` and HEAD that still exist."""
    names = git(root, "diff", "--name-only", f"{base}...HEAD").splitlines()
    return [name for name in names if (root / name).is_file()]


def added_lines(root: Path, base: str, path: str) -> list[int]:
    """Line numbers this change introduced, in the file's current numbering."""
    diff = git(root, "diff", "-U0", f"{base}...HEAD", "--", path)
    lines: list[int] = []
    for header in _HUNK.finditer(diff):
        start = int(header.group(1))
        count = int(header.group(2) or 1)
        lines.extend(range(start, start + count))
    return lines


def guard_lines(path: Path, source: bytes, candidates: list[int], opt_out: str) -> list[int]:
    """The candidates :func:`candidate_lines` picks that do not carry the opt-out marker."""
    lines = source_lines(source)
    wanted = set(candidates)
    picked = []
    for number in candidate_lines(path, source):
        if number in wanted and opt_out not in lines[number - 1]:
            picked.append(number)
    return picked


@dataclass
class GateReport:
    killed: list[str] = field(default_factory=list)
    survived: list[str] = field(default_factory=list)
    unrunnable: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def checked(self) -> int:
        return len(self.killed) + len(self.survived) + len(self.unrunnable)

    @property
    def exit_code(self) -> int:
        """0 covered or nothing to check, 1 a survivor, 2 could not establish coverage."""
        if self.unrunnable:
            return 2
        return 1 if self.survived else 0


def run_gate(
    config: Config,
    base: str,
    *,
    max_mutants: int | None = None,
    timeout: float | None = None,
) -> GateReport:
    """Mutate the newly added guard lines of every changed source file.

    Only a KILLED mutant counts as covered. A mutant whose tests error or time
    out, or that cannot be built, could not establish coverage and is reported
    as unrunnable, so the gate never passes on it.
    """
    report = GateReport()
    budget = max_mutants if max_mutants is not None else config.max_mutants
    limit = timeout if timeout is not None else config.timeout
    for path in changed_files(config.root, base):
        if budget <= 0:
            report.notes.append(f"mutant budget spent, so {path} and later files were not checked")
            break
        suite = config.suite_for(path)
        if suite is None:
            continue
        source_path = config.root / path
        added = added_lines(config.root, base, path)
        lines = guard_lines(source_path, source_path.read_bytes(), added, config.opt_out)
        if not lines:
            continue
        tests = select_tests(config, suite, path)
        if not tests:
            # No test even names this module. Reported, not failed: plenty of
            # files are legitimately covered only through integration paths.
            report.notes.append(f"{path}: no test names this module")
            continue
        lines = lines[:budget]
        budget -= len(lines)
        command, cwd = build_test_command(config, suite, tests)
        try:
            mutants = mutate_lines(
                source_path, lines, command=command, cwd=cwd, timeout=limit, check=suite.check
            )
        except MutationError as exc:
            report.unrunnable.extend(f"{path}:{number}  {exc}" for number in lines)
            continue
        for mutant in mutants:
            entry = f"{path}:{mutant.line}  {mutant.text[:90]}"
            if not mutant.verdict.proven:
                report.unrunnable.append(f"{entry}  ({mutant.verdict.value}: {mutant.detail})")
            elif mutant.verdict is Verdict.KILLED:
                report.killed.append(entry)
            else:
                report.survived.append(entry)
    return report
