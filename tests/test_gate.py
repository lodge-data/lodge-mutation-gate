"""The gate end to end, against a throwaway repository and a real pytest."""

from __future__ import annotations

import shlex
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import git, write

from lodge_mutation_gate import Config, added_lines, guard_lines, parse_config, run_gate
from lodge_mutation_gate.cli import main

PYTEST = f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider {{tests}}"

BASE_SOURCE = """\
def can_read(user, doc):
    return True
"""

CHANGED_SOURCE = """\
def can_read(user, doc):
    if user is None:
        raise PermissionError("anonymous")
    if doc.get("archived"):
        return False
    return True
"""

TESTS = """\
import pytest
from app.access import can_read


def test_anonymous_users_are_refused():
    with pytest.raises(PermissionError):
        can_read(None, {})


def test_a_user_reads_a_live_document():
    assert can_read("u", {}) is True
"""


def _config(root: Path) -> Config:
    return parse_config(
        {
            "suites": [
                {
                    "name": "py",
                    "source": r"^app/.*\.py$",
                    "strategy": "python",
                    "tests-dir": "tests",
                    "command": PYTEST,
                }
            ]
        },
        root,
    )


@pytest.fixture
def change(repo: Path) -> Path:
    """Base commit with an open ``can_read``. HEAD adds guards, one of them untested."""
    write(repo, "app/__init__.py", "")
    write(repo, "app/access.py", BASE_SOURCE)
    write(
        repo, "tests/test_access.py", TESTS.replace("raises(PermissionError)", "raises(Exception)")
    )
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "branch", "base")
    write(repo, "app/access.py", CHANGED_SOURCE)
    write(repo, "tests/test_access.py", TESTS)
    git(repo, "commit", "-q", "-am", "add guards")
    return repo


def test_added_lines_are_the_new_side_of_each_hunk(change: Path) -> None:
    assert added_lines(change, "base", "app/access.py") == [2, 3, 4, 5]


MARKER = "mutation-gate: uncovered"
MODULE = Path("access.py")


def test_only_guard_shaped_added_lines_are_candidates() -> None:
    assert guard_lines(MODULE, CHANGED_SOURCE.encode(), [2, 3, 4, 5], MARKER) == [2, 3, 4, 5]
    assert guard_lines(MODULE, b"x = 1\nimport os\n", [1, 2], MARKER) == []


def test_only_added_lines_without_the_marker_are_candidates() -> None:
    source = CHANGED_SOURCE.replace('"archived"):', f'"archived"):  # {MARKER}').encode()

    assert guard_lines(MODULE, source, [3, 4, 5, 9], MARKER) == [3, 5]


def test_an_added_line_no_statement_starts_on_is_not_a_candidate() -> None:
    source = b"found = [\n    v\n    for v in range(3)\n    if v\n]\nif found:\n    pass\n"

    assert guard_lines(MODULE, source, [4, 6], MARKER) == [6]


def test_an_untested_new_guard_survives_and_fails_the_gate(change: Path) -> None:
    report = run_gate(_config(change), "base")

    # Line 5 is the body of the untested branch. Deleting it outright would be
    # an IndentationError that fails every test, which is not coverage.
    assert [entry.split()[0] for entry in report.survived] == [
        "app/access.py:4",
        "app/access.py:5",
    ]
    assert {entry.split()[0] for entry in report.killed} == {"app/access.py:2", "app/access.py:3"}
    assert report.exit_code == 1
    # The source is back exactly as committed.
    assert (change / "app/access.py").read_text() == CHANGED_SOURCE


def test_the_opt_out_marker_exempts_a_line(change: Path) -> None:
    marked = CHANGED_SOURCE.replace(
        '    if doc.get("archived"):', '    if doc.get("archived"):  # mutation-gate: uncovered'
    ).replace("        return False", "        return False  # mutation-gate: uncovered")
    write(change, "app/access.py", marked)
    git(change, "commit", "-q", "-am", "mark")

    report = run_gate(_config(change), "base")

    assert report.survived == []
    assert report.exit_code == 0


def test_a_suite_that_already_fails_cannot_establish_coverage(change: Path) -> None:
    write(change, "tests/test_access.py", TESTS + "\n\ndef test_broken():\n    assert False\n")
    git(change, "commit", "-q", "-am", "break")

    report = run_gate(_config(change), "base")

    assert report.unrunnable
    assert report.exit_code == 2


def test_a_mutant_whose_tests_error_is_unproven_not_killed(change: Path) -> None:
    # Exits 2, not the test-failure code 1, whenever the file is mutated.
    errors_on_mutants = (
        f"{shlex.quote(sys.executable)} -c "
        + shlex.quote(
            "import re, sys; "
            "sys.exit(2 * bool(re.search(r'if False|\\bpass\\b', open('app/access.py').read())))"
        )
        + " {tests}"
    )
    config = _config(change)
    suite = replace(config.suites[0], command=errors_on_mutants)

    report = run_gate(replace(config, suites=(suite,)), "base")

    assert (report.killed, report.survived) == ([], [])
    assert [entry.split()[0] for entry in report.unrunnable] == [
        f"app/access.py:{line}" for line in (2, 3, 4, 5)
    ]
    assert all("(error: " in entry for entry in report.unrunnable)
    assert report.exit_code == 2


def test_a_dirty_source_file_is_never_rewritten(change: Path) -> None:
    edited = CHANGED_SOURCE + "# local edit\n"
    write(change, "app/access.py", edited)

    report = run_gate(_config(change), "base")

    assert report.exit_code == 2
    assert (change / "app/access.py").read_text() == edited


def test_the_budget_caps_total_mutants(change: Path) -> None:
    report = run_gate(_config(change), "base", max_mutants=2)

    assert report.checked == 2


def test_a_file_no_test_names_is_noted_not_failed(change: Path) -> None:
    write(change, "app/orphan.py", "def f(x):\n    if x:\n        return 1\n")
    git(change, "add", ".")
    git(change, "commit", "-q", "-m", "orphan")

    report = run_gate(_config(change), "base")

    assert any("app/orphan.py: no test names this module" in note for note in report.notes)


def test_the_cli_reads_pyproject_and_exits_with_the_verdict(
    change: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(
        change,
        "pyproject.toml",
        "[[tool.mutation-gate.suites]]\nname = 'py'\nsource = '^app/.*\\.py$'\n"
        f"strategy = 'python'\ntests-dir = 'tests'\ncommand = '''{PYTEST}'''\n",
    )
    git(change, "add", "pyproject.toml")
    git(change, "commit", "-q", "-m", "config")
    monkeypatch.chdir(change)

    assert main(["gate", "--base", "base"]) == 1
