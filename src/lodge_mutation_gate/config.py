"""``[tool.mutation-gate]`` in the repository's ``pyproject.toml``.

Example::

    [tool.mutation-gate]
    max-mutants = 12
    exclude = '(^|/)tests?/|\\.test\\.[jt]sx?$'

    [[tool.mutation-gate.suites]]
    name = "python"
    source = '^src/.*\\.py$'
    strategy = "python"
    tests-dir = "tests"
    command = "python -m pytest -q {tests}"

Each suite claims the changed files its ``source`` regex matches, finds the
test files that plausibly cover one (see :mod:`lodge_mutation_gate.selection`),
and runs ``command`` from ``cwd`` with ``{tests}`` replaced by those test files,
written relative to ``cwd``.
"""

from __future__ import annotations

import math
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from lodge_mutation_gate.commands import CommandTemplateError, fill

if sys.version_info >= (3, 11):  # mutation-gate: uncovered (one branch per Python; CI runs both)
    import tomllib
else:  # pragma: no cover - exercised by the Python 3.10 CI job
    import tomli as tomllib

STRATEGIES = frozenset({"python", "stem"})
DEFAULT_TEST_FILE = {
    "python": r"(^|/)test_[^/]*\.py$|_test\.py$",
    "stem": r"\.(test|spec)\.[cm]?[jt]sx?$",
}
DEFAULT_MAX_TEST_FILES = {"python": 3, "stem": 6}
DEFAULT_MAX_MUTANTS = 12
DEFAULT_OPT_OUT = "mutation-gate: uncovered"

_T = TypeVar("_T")


class ConfigError(ValueError):
    """The configuration is missing or malformed."""


@dataclass(frozen=True)
class Suite:
    name: str
    source: re.Pattern[str]
    strategy: str
    tests_dir: str
    test_file: re.Pattern[str]
    command: str
    cwd: str
    max_test_files: int
    check: str | None = None


@dataclass(frozen=True)
class Config:
    root: Path
    suites: tuple[Suite, ...]
    exclude: re.Pattern[str] | None
    max_mutants: int
    opt_out: str
    timeout: float | None = None

    def suite_for(self, path: str) -> Suite | None:
        """The first suite whose ``source`` claims ``path``, unless it is excluded."""
        if self.exclude is not None and self.exclude.search(path):
            return None
        return next((suite for suite in self.suites if suite.source.search(path)), None)


def _pattern(raw: Any, where: str) -> re.Pattern[str]:
    if not isinstance(raw, str) or not raw:
        raise ConfigError(f"{where} must be a non-empty regular expression string")
    try:
        return re.compile(raw)
    except re.error as exc:
        raise ConfigError(f"{where} is not a valid regular expression: {exc}") from exc


def positive_int(raw: object) -> int:
    """``raw`` when it is an integer above zero, else :class:`ValueError`.

    A boolean is refused although Python counts it as an int: TOML ``true`` is
    not the number 1.
    """
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError("must be a positive integer")
    return raw


def positive_number(raw: object) -> float:
    """``raw`` as a float when it is a finite number above zero, else :class:`ValueError`.

    A boolean is refused, as by :func:`positive_int`, and so are NaN and infinity.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0 < raw < math.inf:
        raise ValueError("must be a positive number")
    return float(raw)


def _setting(validate: Callable[[object], _T], raw: object, where: str) -> _T:
    try:
        return validate(raw)
    except ValueError as exc:
        raise ConfigError(f"{where} {exc}") from exc


def _fillable(template: str, placeholder: str, where: str) -> None:
    try:
        fill(template, placeholder, [])
    except CommandTemplateError as exc:
        raise ConfigError(f"{where}: {exc}") from exc


def _suite(raw: Any, index: int) -> Suite:
    where = f"tool.mutation-gate.suites[{index}]"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a table")
    strategy = raw.get("strategy")
    if strategy not in STRATEGIES:
        raise ConfigError(f"{where}.strategy must be one of {sorted(STRATEGIES)}")
    for key in ("name", "tests-dir", "command"):
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise ConfigError(f"{where}.{key} is required")
    if "{tests}" not in raw["command"]:
        raise ConfigError(f"{where}.command must contain {{tests}}")
    _fillable(raw["command"], "{tests}", f"{where}.command")
    max_test_files = _setting(
        positive_int,
        raw.get("max-test-files", DEFAULT_MAX_TEST_FILES[strategy]),
        f"{where}.max-test-files",
    )
    check = raw.get("check")
    if check is not None:
        if not isinstance(check, str) or not check:
            raise ConfigError(f"{where}.check must be a non-empty command string")
        _fillable(check, "{file}", f"{where}.check")
    return Suite(
        check=check,
        name=raw["name"],
        source=_pattern(raw.get("source"), f"{where}.source"),
        strategy=strategy,
        tests_dir=raw["tests-dir"],
        test_file=_pattern(raw.get("test-file", DEFAULT_TEST_FILE[strategy]), f"{where}.test-file"),
        command=raw["command"],
        cwd=str(raw.get("cwd", ".")),
        max_test_files=max_test_files,
    )


def parse_config(table: dict[str, Any], root: Path) -> Config:
    suites_raw = table.get("suites")
    if not isinstance(suites_raw, list) or not suites_raw:
        raise ConfigError("tool.mutation-gate.suites must list at least one suite")
    max_mutants = _setting(
        positive_int,
        table.get("max-mutants", DEFAULT_MAX_MUTANTS),
        "tool.mutation-gate.max-mutants",
    )
    exclude = table.get("exclude")
    timeout: float | None = None
    if table.get("timeout") is not None:
        timeout = _setting(positive_number, table["timeout"], "tool.mutation-gate.timeout")
    opt_out = table.get("opt-out-marker", DEFAULT_OPT_OUT)
    if not isinstance(opt_out, str) or not opt_out:
        raise ConfigError("tool.mutation-gate.opt-out-marker must be a non-empty string")
    return Config(
        root=root,
        suites=tuple(_suite(raw, index) for index, raw in enumerate(suites_raw)),
        exclude=_pattern(exclude, "tool.mutation-gate.exclude") if exclude is not None else None,
        max_mutants=max_mutants,
        opt_out=opt_out,
        timeout=timeout,
    )


def load_config(root: Path, path: Path | None = None) -> Config:
    """Read the configuration from ``path`` or ``root/pyproject.toml``."""
    source = path or root / "pyproject.toml"
    if not source.is_file():
        raise ConfigError(f"no configuration file at {source}")
    try:
        document = tomllib.loads(source.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{source} is not valid TOML: {exc}") from exc
    table = document.get("tool", {}).get("mutation-gate")
    if not isinstance(table, dict):
        raise ConfigError(f"{source} has no [tool.mutation-gate] table")
    return parse_config(table, root)
