from __future__ import annotations

from pathlib import Path

import pytest

from lodge_mutation_gate import ConfigError, load_config, parse_config
from lodge_mutation_gate.config import positive_int, positive_number

SUITE = {
    "name": "py",
    "source": r"^src/.*\.py$",
    "strategy": "python",
    "tests-dir": "tests",
    "command": "pytest {tests}",
}


def test_a_pyproject_table_loads(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.mutation-gate]\nmax-mutants = 4\nexclude = '^src/generated/'\n\n"
        "[[tool.mutation-gate.suites]]\nname = 'py'\nsource = '^src/.*\\.py$'\n"
        "strategy = 'python'\ntests-dir = 'tests'\ncommand = 'pytest {tests}'\n"
    )

    config = load_config(tmp_path)

    assert config.max_mutants == 4
    assert config.suite_for("src/app.py") is config.suites[0]
    assert config.suite_for("src/generated/app.py") is None
    assert config.suite_for("docs/app.py") is None


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"strategy": "guess"}, "strategy"),
        ({"command": "pytest"}, "{tests}"),
        ({"source": "("}, "regular expression"),
        ({"max-test-files": 0}, "max-test-files"),
        ({"tests-dir": ""}, "tests-dir"),
        ({"max-test-files": True}, "max-test-files"),
        ({"check": ""}, "check must be a non-empty command"),
        ({"check": 5}, "check must be a non-empty command"),
        ({"command": 'pytest "{tests}"'}, "Leave it unquoted"),
        ({"check": "tsc '{file}'"}, "Leave it unquoted"),
    ],
)
def test_a_malformed_suite_is_rejected(override: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config({"suites": [{**SUITE, **override}]}, Path("."))


def test_a_missing_table_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    with pytest.raises(ConfigError, match="no \\[tool.mutation-gate\\] table"):
        load_config(tmp_path)


def test_no_suites_is_rejected() -> None:
    with pytest.raises(ConfigError, match="at least one suite"):
        parse_config({"suites": []}, Path("."))


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"max-mutants": True}, "max-mutants must be a positive integer"),
        ({"max-mutants": 0}, "max-mutants must be a positive integer"),
        ({"max-mutants": 2.5}, "max-mutants must be a positive integer"),
        ({"timeout": True}, "timeout must be a positive number"),
        ({"timeout": -1}, "timeout must be a positive number"),
        ({"timeout": "5"}, "timeout must be a positive number"),
        ({"timeout": float("nan")}, "timeout must be a positive number"),
        ({"timeout": float("inf")}, "timeout must be a positive number"),
    ],
)
def test_a_boolean_or_non_positive_number_is_rejected(
    table: dict[str, object], message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config({"suites": [SUITE], **table}, Path("."))


def test_a_fractional_timeout_is_kept() -> None:
    assert parse_config({"suites": [SUITE], "timeout": 2.5}, Path(".")).timeout == 2.5


def test_an_integer_timeout_becomes_a_float() -> None:
    timeout = parse_config({"suites": [SUITE], "timeout": 3}, Path(".")).timeout

    assert (timeout, type(timeout)) == (3.0, float)


@pytest.mark.parametrize("raw", [True, False, 0, -1, 1.0, "1", None])
def test_positive_int_refuses_anything_but_an_int_above_zero(raw: object) -> None:
    with pytest.raises(ValueError, match="must be a positive integer"):
        positive_int(raw)


@pytest.mark.parametrize("raw", [True, 0, -0.5, float("nan"), float("inf"), "1", None])
def test_positive_number_refuses_anything_but_a_finite_number_above_zero(raw: object) -> None:
    with pytest.raises(ValueError, match="must be a positive number"):
        positive_number(raw)


def test_the_validators_return_what_they_accept() -> None:
    assert positive_int(7) == 7
    assert positive_number(7) == 7.0
    assert positive_number(0.25) == 0.25
