"""Neutralise a line, run the tests, and see whether anything noticed.

A passing suite says the tests ran. It does not say they are load-bearing. The
difference matters most for the code you least want unguarded: a permission
check, an origin check, a bounds check. Those are one line, they are easy to
add a unit test beside, and that test frequently exercises the helper in
isolation while nothing at all covers the call site.

Each mutant gets one of five verdicts:

- KILLED: the test command exited 1, the exit code pytest, vitest, jest and
  mocha use for failing tests. The line is covered.
- SURVIVED: the command passed with the line neutralised. Nothing covers it.
- ERROR: the command failed some other way (pytest exits 2 when collection
  fails, for example). That is not a test noticing the change.
- TIMEOUT: the command ran past the per-mutant limit and was stopped.
- INVALID: no mutant that still parses exists, or the suite's ``check``
  command rejected it, so it was not run.

Only KILLED proves coverage. The file is restored byte for byte after every
mutant, on any exception, and on SIGINT, SIGTERM and SIGHUP.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import FrameType
from typing import Any

from lodge_mutation_gate.commands import CommandTemplateError, fill
from lodge_mutation_gate.mutations import mutation_for, source_lines, statement_lines

# Lines that read like a guard: a conditional, an early exit, or an assertion.
GUARD = re.compile(r"^\s*(if\b|return\b|throw\b|raise\b|assert\b|\|\||&&)")

# Neutralising one of these is a compile error, not a missing behavioural
# test, so reporting it as an uncovered guard is noise that trains people to
# ignore the output.
NOT_A_GUARD = re.compile(r"^\s*(import\b|export\s|from\b|#|//|/\*|\*)")

TEST_FAILURE_EXIT_CODE = 1
MIN_TIMEOUT_SECONDS = 60.0
TIMEOUT_FACTOR = 5
_RESTORE_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Verdict(str, Enum):
    KILLED = "killed"
    SURVIVED = "survived"
    ERROR = "error"
    TIMEOUT = "timeout"
    INVALID = "invalid"

    @property
    def proven(self) -> bool:
        """Whether the run settled coverage either way. Every other verdict is unproven."""
        return self is Verdict.KILLED or self is Verdict.SURVIVED


@dataclass(frozen=True)
class Mutant:
    line: int  # 1-indexed
    text: str
    verdict: Verdict
    detail: str  # what was changed, or why the verdict is not a plain pass or fail


class MutationError(RuntimeError):
    """The mutation run could not produce a trustworthy answer."""


@dataclass(frozen=True)
class Outcome:
    returncode: int | None  # None when the command was stopped at the timeout
    seconds: float


def run_command(command: str, cwd: Path, *, timeout: float | None) -> Outcome:
    """Run ``command`` in its own process group and stop the whole group at ``timeout``.

    ``shell=True`` is deliberate: the command is one the developer wrote to
    describe their own suite, often a pipeline, and runs at exactly the trust
    level of typing it into their terminal. Killing the group, not only the
    shell, stops the test runner the shell started.
    """
    started = time.monotonic()
    process = subprocess.Popen(  # noqa: S602 - see docstring
        command,
        shell=True,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        returncode: int | None = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(process)
        returncode = None
    except BaseException:
        _kill_group(process)
        raise
    return Outcome(returncode=returncode, seconds=time.monotonic() - started)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    # Once the leader is reaped its pid, which is also the group id, may be
    # reused by an unrelated process, so the group is only signalled before.
    if process.returncode is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait()


def is_guard_line(line: str) -> bool:
    """Whether a line reads like a guard: a branch, raise, assert or early exit."""
    return bool(GUARD.match(line)) and not NOT_A_GUARD.match(line)


def candidate_lines(path: Path, source: bytes, *, contains: str | None = None) -> list[int]:
    """1-indexed lines worth mutating: guard-shaped ones, or those containing text.

    A line no statement starts on, such as the ``if`` clause of a multi-line
    comprehension, is never one. See :func:`statement_lines`.
    """
    statements = statement_lines(path, source)
    picked = []
    for number, line in enumerate(source_lines(source), start=1):
        if statements is not None and number not in statements:
            continue
        if _wanted(line, contains):
            picked.append(number)
    return picked


def _wanted(line: str, contains: str | None) -> bool:
    if contains is None:
        return is_guard_line(line)
    return contains in line and not NOT_A_GUARD.match(line)


def is_dirty(path: Path) -> bool:
    """Whether git reports uncommitted changes to ``path``."""
    completed = subprocess.run(
        ["git", "status", "--porcelain", "--", path.name],
        cwd=path.parent,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if completed.returncode != 0:
        raise MutationError(f"git status failed for {path}: {completed.stderr.strip()}")
    return bool(completed.stdout.strip())


class Stamps:
    """Modification times for successive versions of one file, each newer than the last.

    Caches keyed on a file's modification time and size can hand back a stale
    result when a rewrite keeps both. Python's ``__pycache__`` compares whole
    seconds, so ``x < 0`` replaced with ``False`` (same length) and written in
    the same second as the original would run the original's bytecode and
    survive. Every write here is dated at least two seconds (the coarsest
    common filesystem resolution) after the previous one, and never before
    now, so no cache entry matches and build tools that compare times rebuild.
    """

    STEP_NS = 2_000_000_000

    def __init__(self, path: Path) -> None:
        self._last_ns = path.stat().st_mtime_ns

    def next(self) -> int:
        self._last_ns = max(time.time_ns(), self._last_ns + self.STEP_NS)
        return self._last_ns


def write_atomically(path: Path, content: bytes, *, mtime_ns: int | None = None) -> None:
    """Replace ``path`` with ``content`` so a kill never leaves half a file.

    ``mtime_ns``, when given, is the modification time the new file gets.
    """
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
        os.chmod(temporary, path.stat().st_mode)
        if mtime_ns is not None:
            os.utime(temporary, ns=(mtime_ns, mtime_ns))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


@contextmanager
def _restored_on_exit(path: Path, original: bytes, stamps: Stamps) -> Iterator[None]:
    """Put ``original`` back on exit, on any exception, and on SIGINT, SIGTERM and SIGHUP.

    Signal handlers can only be installed from the main thread. Elsewhere the
    ``finally`` still restores the file on every exception.
    """
    installed: dict[signal.Signals, Any] = {}

    def restore_and_stop(signum: int, frame: FrameType | None) -> None:
        write_atomically(path, original, mtime_ns=stamps.next())
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + signum)

    if threading.current_thread() is threading.main_thread():
        for signum in _RESTORE_SIGNALS:
            installed[signum] = signal.signal(signum, restore_and_stop)
    try:
        yield
    finally:
        write_atomically(path, original, mtime_ns=stamps.next())
        for signum, previous in installed.items():
            signal.signal(signum, previous)


def _check_command(check: str, path: Path, cwd: Path) -> str:
    try:
        return fill(check, "{file}", [os.path.relpath(path, cwd)])
    except CommandTemplateError as exc:
        raise MutationError(f"check command: {exc}") from exc


def mutate_lines(
    path: Path,
    line_numbers: list[int],
    *,
    command: str,
    cwd: Path,
    allow_dirty: bool = False,
    timeout: float | None = None,
    check: str | None = None,
) -> list[Mutant]:
    """Neutralise each line in turn, run ``command``, and report what it noticed.

    ``timeout`` is the limit per mutant run in seconds. Without one it is five
    times the unmutated run, and at least a minute. ``check``, when given, runs
    before the tests on every mutant (``{file}`` is replaced with the mutated
    file), and a mutant it rejects is INVALID rather than run.

    Raises :class:`MutationError` when the answer would mean nothing: the file
    has uncommitted changes (a hard kill would leave the mutant on disk over
    them), a line number is out of range, or the suite or check already fails
    unmutated.
    """
    if not path.is_file():
        raise MutationError(f"no such file: {path}")
    # Through a symlink, the atomic replace would swap the link for a file.
    path = path.resolve()
    if not allow_dirty and is_dirty(path):
        raise MutationError(
            f"{path} has uncommitted changes. Mutation rewrites it in place, and a "
            "hard kill would leave the mutant on disk with your edits lost. Commit "
            "first, or allow a dirty file explicitly."
        )
    original = path.read_bytes()
    lines = source_lines(original)
    for number in line_numbers:
        if not 1 <= number <= len(lines):
            raise MutationError(f"{path} has no line {number}")

    check_command = _check_command(check, path, cwd) if check is not None else None
    if (
        check_command is not None
        and run_command(check_command, cwd, timeout=timeout).returncode != 0
    ):
        raise MutationError(f"the check command already fails unmutated: {check_command}")
    baseline = run_command(command, cwd, timeout=timeout)
    if baseline.returncode is None:
        raise MutationError(f"the suite ran past the {timeout}s timeout without any mutation")
    if baseline.returncode != 0:
        raise MutationError(
            "the suite already fails without any mutation, so nothing it says "
            "about a mutant means anything. Fix or narrow the test command first."
        )
    limit = (
        timeout
        if timeout is not None
        else max(MIN_TIMEOUT_SECONDS, TIMEOUT_FACTOR * baseline.seconds)
    )

    mutants: list[Mutant] = []
    stamps = Stamps(path)
    with _restored_on_exit(path, original, stamps):
        for number in line_numbers:
            text = lines[number - 1].strip()
            verdict, detail = _run_mutant(
                path,
                original,
                number,
                command=command,
                cwd=cwd,
                timeout=limit,
                check=check_command,
                stamps=stamps,
            )
            mutants.append(Mutant(line=number, text=text, verdict=verdict, detail=detail))
    return mutants


def _run_mutant(
    path: Path,
    original: bytes,
    number: int,
    *,
    command: str,
    cwd: Path,
    timeout: float,
    check: str | None,
    stamps: Stamps,
) -> tuple[Verdict, str]:
    mutation = mutation_for(path, original, number)
    if mutation.source is None:
        return Verdict.INVALID, mutation.description
    write_atomically(path, mutation.source, mtime_ns=stamps.next())
    try:
        if check is not None and run_command(check, cwd, timeout=timeout).returncode != 0:
            return Verdict.INVALID, f"{mutation.description}, and the check command rejected it"
        outcome = run_command(command, cwd, timeout=timeout)
    finally:
        write_atomically(path, original, mtime_ns=stamps.next())
    if outcome.returncode is None:
        return Verdict.TIMEOUT, f"{mutation.description}, and the tests ran past {timeout:.0f}s"
    if outcome.returncode == 0:
        return Verdict.SURVIVED, mutation.description
    if outcome.returncode == TEST_FAILURE_EXIT_CODE:
        return Verdict.KILLED, mutation.description
    return Verdict.ERROR, (
        f"{mutation.description}, and the tests exited {outcome.returncode}, "
        "which is not a test failure"
    )
