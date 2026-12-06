"""Every path through the command line, against throwaway repositories."""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import git, write

from lodge_mutation_gate.cli import _count_flag, _seconds_flag, build_parser, main

PYTEST = f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider"


# These run first: with -x, a broken number parser fails here in milliseconds
# instead of hanging a gate run below that relies on the timeout it parses.
def test_number_flags_return_the_number_they_parse() -> None:
    assert _seconds_flag("1.5") == 1.5
    assert _count_flag("3") == 3


def test_number_flags_keep_their_value() -> None:
    args = build_parser().parse_args(["gate", "--timeout", "2.5", "--max", "4"])

    assert (args.timeout, args.max) == (2.5, 4)


def _config(command: str, **extra: str) -> str:
    keys = "".join(f"{key} = {value}\n" for key, value in extra.items())
    return (
        "[tool.mutation-gate]\n"
        f"{keys}"
        "[[tool.mutation-gate.suites]]\nname = 'py'\nsource = '^app/.*\\.py$'\n"
        f"strategy = 'python'\ntests-dir = 'tests'\ncommand = '''{command}'''\n"
    )


@pytest.fixture
def project(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``base`` has an open ``allow``. HEAD adds a guard its test covers."""
    write(repo, "app/__init__.py", "")
    write(repo, "app/rules.py", "def allow(n):\n    return True\n")
    write(
        repo,
        "tests/test_rules.py",
        "from app.rules import allow\n\ndef test_negative():\n    assert allow(-1) is False\n",
    )
    write(repo, "pyproject.toml", _config(f"{PYTEST} {{tests}}"))
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "branch", "base")
    write(
        repo,
        "app/rules.py",
        "def allow(n):\n    if n < 0:\n        return False\n    return True\n",
    )
    git(repo, "commit", "-q", "-am", "guard")
    monkeypatch.chdir(repo)
    return repo


def test_a_fully_covered_change_passes(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["gate", "--base", "base"])

    out = capsys.readouterr()
    assert code == 0
    assert "all 2 newly added guard line(s) are covered" in out.out
    assert out.err == ""


def test_nothing_to_mutate_passes(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["gate", "--base", "HEAD"]) == 0
    assert "no newly added guard lines to mutate" in capsys.readouterr().out


def test_unproven_lines_exit_two_and_say_why(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    errors_on_mutants = (
        f"{shlex.quote(sys.executable)} -c "
        + shlex.quote("import sys; sys.exit(2 * ('if False' in open('app/rules.py').read()))")
        + " {tests}"
    )
    write(project, "pyproject.toml", _config(errors_on_mutants))
    git(project, "commit", "-q", "-am", "erroring suite")

    code = main(["gate", "--base", "base"])

    out = capsys.readouterr().out
    assert code == 2
    assert "unproven app/rules.py:2" in out
    assert "error: condition replaced with False, and the tests exited 2" in out
    assert "could not be checked, so their coverage is unproven" in out


def test_notes_are_printed(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(project, "app/orphan.py", "def f(x):\n    if x:\n        return 1\n")
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "orphan")

    main(["gate", "--base", "base"])

    assert "note     app/orphan.py: no test names this module" in capsys.readouterr().out


def test_the_timeout_flag_reaches_every_mutant(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    hangs_on_mutants = (
        f"{shlex.quote(sys.executable)} -c "
        + shlex.quote("import time; 'if False' in open('app/rules.py').read() and time.sleep(60)")
        + " {tests}"
    )
    write(project, "pyproject.toml", _config(hangs_on_mutants))
    git(project, "commit", "-q", "-am", "hanging suite")

    code = main(["gate", "--base", "base", "--timeout", "1", "--max", "1"])

    assert code == 2
    assert "timeout: condition replaced with False" in capsys.readouterr().out


def test_a_timeout_in_the_config_is_used(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(project, "pyproject.toml", _config(f"{PYTEST} {{tests}}", timeout="0"))
    git(project, "commit", "-q", "-am", "bad timeout")

    assert main(["gate", "--base", "base"]) == 2
    assert "timeout must be a positive number" in capsys.readouterr().err


def test_a_missing_config_is_reported_on_stderr(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo)

    assert main(["gate"]) == 2
    assert "lodge-mutation-gate: no configuration file at" in capsys.readouterr().err


def test_a_bad_base_is_a_git_error(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["gate", "--base", "no-such-ref"]) == 2
    assert "git diff" in capsys.readouterr().err


def test_outside_a_repository_is_a_git_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)

    assert main(["gate"]) == 2
    assert "rev-parse" in capsys.readouterr().err


# --- mutate ------------------------------------------------------------------------


def _mutate(*argv: str) -> int:
    return main(["mutate", "--file", "app/rules.py", "--test", f"{PYTEST} tests", *argv])


def test_mutate_one_line(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _mutate("--line", "2") == 0
    out = capsys.readouterr().out
    assert "killed   line 2: if n < 0:" in out
    assert "every mutant was killed" in out


def test_mutate_reports_a_survivor(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(project, "tests/test_rules.py", "def test_nothing():\n    pass\n")
    git(project, "commit", "-q", "-am", "weaken")

    assert _mutate("--contains", "n < 0") == 1
    assert "1 mutant(s) survived" in capsys.readouterr().out


def test_mutate_limits_the_candidates(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _mutate("--max", "1") == 0
    out = capsys.readouterr().out
    assert "3 candidates, limiting to the first 1 (raise with --max)" in out
    assert out.count("line ") == 1


def test_mutate_explains_an_unproven_mutant(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rejects = f"{shlex.quote(sys.executable)} -c " + shlex.quote(
        "import sys; sys.exit('False:' in open(sys.argv[1]).read())"
    )

    code = _mutate("--line", "2", "--check", f"{rejects} {{file}}")

    out = capsys.readouterr().out
    assert code == 2
    assert "INVALID  line 2: if n < 0:" in out
    assert "the check command rejected it" in out


def test_mutate_a_missing_file(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["mutate", "--file", "nope.py", "--test", "true"])

    assert code == 2
    assert "no such file: nope.py" in capsys.readouterr().err


def test_mutate_with_nothing_matching(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _mutate("--contains", "no such text") == 2
    assert "no lines matched" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("flag", "message"),
    [
        ("--timeout=0", "must be a positive number of seconds"),
        ("--timeout=-1", "must be a positive number of seconds"),
        ("--timeout=nan", "must be a positive number of seconds"),
        ("--timeout=inf", "must be a positive number of seconds"),
        ("--timeout=soon", "must be a positive number of seconds"),
        ("--max=0", "must be a positive integer"),
        ("--line=0", "must be a positive integer"),
        ("--line=1.5", "must be a positive integer"),
    ],
)
def test_non_positive_numbers_are_rejected(
    project: Path, flag: str, message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        _mutate(flag)

    assert caught.value.code == 2
    assert message in capsys.readouterr().err


def test_mutate_skips_a_guard_shaped_line_no_statement_starts_on(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The comprehension's ``if`` contains ``n < 0`` too, but neutralising it
    # would not be a statement, so only line 4 is a candidate.
    source = "def allow(n):\n    found = [\n        v for v in [n]\n        if n < 0\n    ]\n"
    source += "    if n < 0:\n        return False\n    return True\n"
    write(project, "app/rules.py", source)
    git(project, "commit", "-q", "-am", "comprehension")

    assert _mutate("--contains", "n < 0") == 0
    out = capsys.readouterr().out
    assert "killed   line 6: if n < 0:" in out
    assert "line 4" not in out


def test_the_module_entry_point_and_program_name(project: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "lodge_mutation_gate", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert completed.stdout.startswith("usage: lodge-mutation-gate")


def test_output_order_is_kept_when_piped(project: Path) -> None:
    # Everything goes to one stream, so a CI log cannot show the summary above
    # the lines it summarises.
    completed = subprocess.run(
        [sys.executable, "-m", "lodge_mutation_gate", "gate", "--base", "base"],
        capture_output=True,
        text=True,
    )

    lines = completed.stdout.splitlines()
    assert completed.returncode == 0
    assert completed.stderr == ""
    assert lines[-1].startswith("all 2 newly added guard line(s) are covered")
    assert all(line.startswith("  killed") for line in lines[:2])


def test_mutate_numbers_lines_the_way_git_does(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A form feed is a line break to str.splitlines, not to git, so the guard
    # is on git's line 3 and must be reported there.
    source = "def allow(n):\n    page = 1  # \x0c\n    if n < 0:\n"
    source += "        return False\n    return True\n"
    write(project, "app/rules.py", source)
    git(project, "commit", "-q", "-am", "paged")

    assert _mutate("--contains", "n < 0") == 0
    assert "killed   line 3: if n < 0:" in capsys.readouterr().out


def test_the_gate_says_which_lines_no_test_covers(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Still imports the module, so it is selected, but checks nothing.
    write(
        project,
        "tests/test_rules.py",
        "from app.rules import allow\n\ndef test_runs():\n    allow(1)\n",
    )
    git(project, "commit", "-q", "-am", "weaken")

    assert main(["gate", "--base", "base"]) == 1
    out = capsys.readouterr().out
    assert "newly added guard line(s) are not covered" in out
    assert "mutation-gate: uncovered" in out
