from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import git, write

from lodge_mutation_gate import MutationError, Verdict, mutate_lines
from lodge_mutation_gate.cli import main
from lodge_mutation_gate.mutate import candidate_lines


def test_imports_and_comments_are_never_candidates() -> None:
    source = b"import os\nfrom x import y\n# if x\nif ready:\n    return 1\n"
    assert candidate_lines(Path("module.py"), source) == [4, 5]
    assert candidate_lines(Path("module.py"), source, contains="ready") == [4]


@pytest.mark.parametrize("contains", [None, "if"])
def test_a_line_no_statement_starts_on_is_never_a_candidate(contains: str | None) -> None:
    source = b"values = [\n    v\n    for v in range(3)\n    if v\n]\nif values:\n    pass\n"

    assert candidate_lines(Path("module.py"), source, contains=contains) == [6]


def test_every_line_of_a_text_file_can_be_a_candidate() -> None:
    # Statements are only known for Python, so nothing is filtered here.
    source = b"const v = [\n  1,\n].filter(x =>\n  x)\nif (v) {\n}\n"

    assert candidate_lines(Path("module.js"), source) == [5]
    assert candidate_lines(Path("module.js"), source, contains="x") == [3, 4]


def test_only_killed_and_survived_settle_coverage() -> None:
    assert [verdict for verdict in Verdict if verdict.proven] == [
        Verdict.KILLED,
        Verdict.SURVIVED,
    ]


@pytest.fixture
def covered(repo: Path) -> Path:
    write(
        repo,
        "guard.py",
        "def check(x):\n    if x < 0:\n        raise ValueError(x)\n    return x\n",
    )
    write(
        repo,
        "test_guard.py",
        "import pytest\nfrom guard import check\n\n"
        "def test_negative():\n    with pytest.raises(ValueError):\n        check(-1)\n",
    )
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "guard")
    return repo


def _pytest() -> str:
    return f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider test_guard.py"


def test_a_covered_guard_is_killed_and_the_file_restored(covered: Path) -> None:
    original = (covered / "guard.py").read_text()

    mutants = mutate_lines(covered / "guard.py", [2, 3, 4], command=_pytest(), cwd=covered)

    assert [m.verdict for m in mutants] == [Verdict.KILLED, Verdict.KILLED, Verdict.SURVIVED]
    assert (covered / "guard.py").read_text() == original


def test_every_write_is_dated_after_the_last(covered: Path) -> None:
    # ``x < 0`` and ``False`` are the same length. Python reuses __pycache__
    # bytecode when size and whole-second mtime match, so a mutant written in
    # the original's second would run the original's bytecode and survive.
    # Pin the original's time to now so every mutant falls in that second.
    guard = covered / "guard.py"
    now = time.time_ns()
    os.utime(guard, ns=(now, now))
    record = (
        f"{shlex.quote(sys.executable)} -c "
        "\"import os; s = os.stat('guard.py'); "
        "open('stamps.txt', 'a').write(f'{s.st_mtime_ns} {s.st_size}\\n')\""
    )

    mutants = mutate_lines(guard, [2, 4], command=f"{record} && {_pytest()}", cwd=covered)

    assert [m.verdict for m in mutants] == [Verdict.KILLED, Verdict.SURVIVED]
    # The baseline run, then each mutant: never earlier than the last, never in its second.
    seen = [int(line.split()[0]) for line in (covered / "stamps.txt").read_text().splitlines()]
    assert len(seen) == 3
    gaps = [later - earlier for earlier, later in zip(seen, seen[1:], strict=False)]
    assert min(gaps) >= 2_000_000_000
    # The restored original is newer still, so make-style builds redo what a mutant built.
    assert guard.stat().st_mtime_ns - seen[-1] >= 2_000_000_000


def test_an_out_of_range_line_is_a_usage_error(covered: Path) -> None:
    with pytest.raises(MutationError, match="no line 99"):
        mutate_lines(covered / "guard.py", [99], command=_pytest(), cwd=covered)


def test_the_cli_mutates_one_file(covered: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(covered)

    code = main(["mutate", "--file", "guard.py", "--contains", "raise", "--test", _pytest()])

    assert code == 0


# --- what counts as a kill ----------------------------------------------------------


def _python_c(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def _when_mutated(action: str) -> str:
    """A test command that passes on the committed file and runs ``action`` on a mutant."""
    return _python_c(
        "import os, sys, time\n"
        "mutated = 'False' in open('guard.py').read()\n"
        f"{action if action else 'pass'} if mutated else None\n"
    )


def test_only_a_test_failure_exit_code_counts_as_killed(covered: Path) -> None:
    mutants = mutate_lines(
        covered / "guard.py", [2], command=_when_mutated("sys.exit(2)"), cwd=covered
    )

    assert mutants[0].verdict is Verdict.ERROR
    assert "exited 2, which is not a test failure" in mutants[0].detail


def test_exit_code_one_is_killed(covered: Path) -> None:
    mutants = mutate_lines(
        covered / "guard.py", [2], command=_when_mutated("sys.exit(1)"), cwd=covered
    )

    assert mutants[0].verdict is Verdict.KILLED


def test_a_mutant_that_hangs_is_stopped_at_the_timeout(covered: Path) -> None:
    started = time.monotonic()

    mutants = mutate_lines(
        covered / "guard.py",
        [2],
        command=_when_mutated("time.sleep(20)"),
        cwd=covered,
        timeout=1,
    )

    # Shorter than the sleep: a runner left alive would hold the call to 20s.
    assert mutants[0].verdict is Verdict.TIMEOUT
    assert time.monotonic() - started < 15
    assert "if x < 0:" in (covered / "guard.py").read_text()


def test_the_timeout_stops_the_test_runner_the_shell_started(covered: Path) -> None:
    pid_file = covered / "runner.pid"
    command = _when_mutated(
        f"(open({str(pid_file)!r}, 'w').write(str(os.getpid())), time.sleep(20))"
    )

    mutate_lines(covered / "guard.py", [2], command=f"{command} ; true", cwd=covered, timeout=1)

    runner = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _alive(runner):
        time.sleep(0.05)
    assert not _alive(runner)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_baseline_that_times_out_is_a_usage_error(covered: Path) -> None:
    with pytest.raises(MutationError, match="timeout without any mutation"):
        mutate_lines(
            covered / "guard.py",
            [2],
            command=_python_c("import time; time.sleep(30)"),
            cwd=covered,
            timeout=0.5,
        )


def test_a_line_with_no_safe_mutant_is_invalid_and_not_run(repo: Path) -> None:
    write(repo, "comp.py", "values = [\n    v\n    for v in range(3)\n    if v\n]\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "comp")

    mutants = mutate_lines(repo / "comp.py", [4], command=_python_c("pass"), cwd=repo)

    assert mutants[0].verdict is Verdict.INVALID


def test_a_mutant_the_check_command_rejects_is_invalid(covered: Path) -> None:
    rejects_mutants = _python_c("import sys; sys.exit('False' in open(sys.argv[1]).read())")

    mutants = mutate_lines(
        covered / "guard.py",
        [2],
        command=_pytest(),
        cwd=covered,
        check=f"{rejects_mutants} {{file}}",
    )

    assert mutants[0].verdict is Verdict.INVALID
    assert "check command rejected it" in mutants[0].detail


def test_a_check_that_fails_unmutated_is_a_usage_error(covered: Path) -> None:
    with pytest.raises(MutationError, match="check command already fails"):
        mutate_lines(
            covered / "guard.py", [2], command=_pytest(), cwd=covered, check=_python_c("exit(1)")
        )


def test_a_dirty_file_is_refused_unless_allowed(covered: Path) -> None:
    (covered / "guard.py").write_text((covered / "guard.py").read_text() + "\n")

    with pytest.raises(MutationError, match="uncommitted changes"):
        mutate_lines(covered / "guard.py", [2], command=_pytest(), cwd=covered)
    assert mutate_lines(covered / "guard.py", [2], command=_pytest(), cwd=covered, allow_dirty=True)


# --- the file comes back exactly ------------------------------------------------------


def test_crlf_and_the_file_mode_are_restored_byte_for_byte(repo: Path) -> None:
    source = b"def check(x):\r\n    if x < 0:\r\n        raise ValueError(x)\r\n    return x\r\n"
    (repo / "guard.py").write_bytes(source)
    (repo / "guard.py").chmod(0o755)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "crlf")

    mutate_lines(repo / "guard.py", [2, 3, 4], command=_python_c("pass"), cwd=repo)

    assert (repo / "guard.py").read_bytes() == source
    assert (repo / "guard.py").stat().st_mode & 0o777 == 0o755
    assert sorted(p.name for p in repo.iterdir()) == [".git", "README", "guard.py"]


def test_a_symlinked_file_is_mutated_through_the_link(covered: Path) -> None:
    (covered / "link.py").symlink_to("guard.py")
    original = (covered / "guard.py").read_bytes()

    mutants = mutate_lines(covered / "link.py", [2], command=_pytest(), cwd=covered)

    assert [m.verdict for m in mutants] == [Verdict.KILLED]
    assert (covered / "link.py").is_symlink()
    assert (covered / "guard.py").read_bytes() == original


def test_a_quoted_file_placeholder_in_the_check_is_refused(covered: Path) -> None:
    with pytest.raises(MutationError, match="Leave it unquoted"):
        mutate_lines(
            covered / "guard.py", [2], command=_pytest(), cwd=covered, check='true "{file}"'
        )


def test_a_reaped_runner_is_never_signalled_by_group(monkeypatch: pytest.MonkeyPatch) -> None:
    # Its pid, which is also the group id, may already belong to someone else.
    from lodge_mutation_gate import mutate

    process = subprocess.Popen(["true"])
    process.wait()
    signalled: list[int] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signalled.append(pid))

    mutate._kill_group(process)

    assert signalled == []


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_mid_run_restores_the_file_and_stops_the_tests(covered: Path, signum: int) -> None:
    original = (covered / "guard.py").read_bytes()
    pid_file = covered / "runner.pid"
    command = _when_mutated(
        f"(open({str(pid_file)!r}, 'w').write(str(os.getpid())), time.sleep(60))"
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "lodge_mutation_gate",
            "mutate",
            "--file",
            "guard.py",
            "--line",
            "2",
            "--test",
            command,
        ],
        cwd=covered,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 30
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pid_file.exists(), "the mutant run never started"
    assert (covered / "guard.py").read_bytes() != original

    process.send_signal(signum)
    code = process.wait(timeout=30)

    assert (covered / "guard.py").read_bytes() == original
    assert code != 0
    runner = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _alive(runner):
        time.sleep(0.05)
    assert not _alive(runner)


def test_an_interrupt_while_waiting_stops_the_runner_and_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lodge_mutation_gate import mutate

    pid_file = tmp_path / "runner.pid"
    real_wait = subprocess.Popen.wait
    calls = [0]

    def interrupted_once(self: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        calls[0] += 1
        if calls[0] == 1:
            deadline = time.monotonic() + 5
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            raise KeyboardInterrupt
        return real_wait(self, timeout=timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", interrupted_once)
    command = _python_c(
        f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(20)"
    )

    with pytest.raises(KeyboardInterrupt):
        mutate.run_command(command, tmp_path, timeout=None)

    runner = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _alive(runner):
        time.sleep(0.05)
    assert not _alive(runner)


def test_a_failed_write_leaves_the_file_and_no_temporary_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lodge_mutation_gate import mutate

    target = tmp_path / "guard.py"
    target.write_bytes(b"original\n")

    def refuse(_src: object, _dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", refuse)

    with pytest.raises(OSError, match="disk full"):
        mutate.write_atomically(target, b"mutant\n")

    assert target.read_bytes() == b"original\n"
    assert [p.name for p in tmp_path.iterdir()] == ["guard.py"]


def test_sigint_restores_the_file_and_raises_keyboard_interrupt(tmp_path: Path) -> None:
    from lodge_mutation_gate import mutate

    target = tmp_path / "guard.py"
    target.write_bytes(b"original\n")

    with pytest.raises(KeyboardInterrupt):
        with mutate._restored_on_exit(target, b"original\n", mutate.Stamps(target)):
            target.write_bytes(b"mutant\n")
            os.kill(os.getpid(), signal.SIGINT)
            time.sleep(5)

    assert target.read_bytes() == b"original\n"


def test_an_empty_file_has_no_line_one(repo: Path) -> None:
    write(repo, "empty.py", "")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "empty")

    with pytest.raises(MutationError, match="has no line 1"):
        mutate_lines(repo / "empty.py", [1], command=_python_c("exit(0)"), cwd=repo)


def test_a_suite_that_fails_unmutated_is_a_usage_error(covered: Path) -> None:
    with pytest.raises(MutationError, match="already fails without any mutation"):
        mutate_lines(covered / "guard.py", [2], command=_python_c("exit(1)"), cwd=covered)
