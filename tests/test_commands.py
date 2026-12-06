"""Placeholders are filled only where shell quoting keeps their value inert."""

from __future__ import annotations

import subprocess

import pytest

from lodge_mutation_gate.commands import CommandTemplateError, fill


def test_values_are_quoted_for_the_shell() -> None:
    command = fill("pytest -q {tests}", "{tests}", ["tests/test_a.py", "tests/b c.py"])

    assert command == "pytest -q tests/test_a.py 'tests/b c.py'"


def test_a_hostile_file_name_stays_one_inert_argument(tmp_path: object) -> None:
    command = fill("printf %s {file}", "{file}", ["$(echo pwned).py"])

    out = subprocess.run(command, shell=True, capture_output=True, text=True, check=True)

    assert out.stdout == "$(echo pwned).py"


@pytest.mark.parametrize(
    "template",
    ['tsc "{file}"', "tsc '{file}'", 'sh -c "lint {file} && true"'],
)
def test_a_quoted_placeholder_is_refused(template: str) -> None:
    with pytest.raises(CommandTemplateError, match="Leave it unquoted"):
        fill(template, "{file}", ["$(id).py"])


@pytest.mark.parametrize(
    "template",
    ['echo "done" && tsc {file}', "echo 'a' {file} \"b\"", 'echo \\" {file}'],
)
def test_a_placeholder_outside_quotes_is_filled(template: str) -> None:
    assert "x.py" in fill(template, "{file}", ["x.py"])
