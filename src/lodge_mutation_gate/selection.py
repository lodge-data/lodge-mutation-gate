"""Finding the cheapest test selection that could plausibly cover a file.

Two strategies:

``stem``
    Test files under ``tests-dir`` whose text mentions the changed file's stem.
    Good for JavaScript and TypeScript, where tests import by relative path.

``python``
    Test files that mention the module name, narrowed to those importing the
    module's dotted path when any do, then ranked by name: ``test_<pkg>_<mod>``
    first, then ``test_<mod>``, then ``test_<mod>_*``, then ``*_<mod>``. Only
    the best rank and the one after it are kept, so a module named ``dispatch``
    selects ``test_notification_dispatch.py`` rather than every test that
    happens to say "dispatch".

    A private module (``_match.py``) is the exception. Its code is reached
    through the package that re-exports it, so tests rarely name it, and the
    ones that do are usually about its internals. Every test that imports the
    package (or the module) is selected, direct importers first.
"""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath

from lodge_mutation_gate.commands import fill
from lodge_mutation_gate.config import Config, Suite

_SKIP_DIRS = frozenset({"node_modules", "__pycache__", ".git", ".venv", "dist", "build"})


def find_test_files(root: Path, suite: Suite) -> list[str]:
    """Every test file under the suite's ``tests-dir``, as sorted repo-relative paths."""
    base = root / suite.tests_dir
    found: list[str] = []
    for directory, subdirs, files in os.walk(base):
        subdirs[:] = sorted(d for d in subdirs if d not in _SKIP_DIRS and not d.startswith("."))
        for name in files:
            relative = (Path(directory) / name).relative_to(root).as_posix()
            if suite.test_file.search(relative):
                found.append(relative)
    return sorted(found)


def _mentioning(root: Path, candidates: list[str], needle: str) -> dict[str, str]:
    """The candidates whose text contains ``needle``, mapped to that text."""
    mentioning: dict[str, str] = {}
    for candidate in candidates:
        try:
            text = (root / candidate).read_text(errors="replace")
        except OSError:
            continue
        if needle in text:
            mentioning[candidate] = text
    return mentioning


def _select_stem(root: Path, suite: Suite, path: str) -> list[str]:
    stem = PurePosixPath(path).stem
    return list(_mentioning(root, find_test_files(root, suite), stem))[: suite.max_test_files]


def _import_pattern(parent: str, module: str) -> re.Pattern[str]:
    """An import of ``parent.module``, written either way.

    Only the package and module are matched, not the full path from the
    repository root: under a ``src/`` layout or a monorepo the import never
    carries the directories above the package.
    """
    dotted = rf"\b{re.escape(parent)}\.{re.escape(module)}\b"
    from_import = (
        rf"\bfrom\s+(?:[\w.]+\.)?{re.escape(parent)}\s+import\b[^\n]*\b{re.escape(module)}\b"
    )
    return re.compile(f"{dotted}|{from_import}")


def _package_import_pattern(parent: str) -> re.Pattern[str]:
    """An import of package ``parent`` or anything under it, written either way."""
    name = re.escape(parent)
    return re.compile(
        rf"^\s*(?:import\s+(?:[\w.]+\.)?{name}\b|from\s+(?:[\w.]+\.)?{name}(?:\.\w+)*\s+import\b)",
        re.MULTILINE,
    )


def _select_private(root: Path, suite: Suite, parent: str, module: str) -> list[str]:
    imports_package = _package_import_pattern(parent)
    imports_module = _import_pattern(parent, module)
    selected: list[tuple[bool, str]] = []
    for candidate in find_test_files(root, suite):
        try:
            text = (root / candidate).read_text(errors="replace")
        except OSError:
            continue
        if imports_package.search(text):
            selected.append((not imports_module.search(text), candidate))
    return [candidate for _indirect, candidate in sorted(selected)][: suite.max_test_files]


def _select_python(root: Path, suite: Suite, path: str) -> list[str]:
    source = PurePosixPath(path)
    package = source.stem == "__init__"
    module = source.parent.name if package else source.stem
    if not package and module.startswith("_"):
        return _select_private(root, suite, source.parent.name, module)
    texts = _mentioning(root, find_test_files(root, suite), module)
    if not texts:
        return []
    tests = list(texts)
    imports = _import_pattern(source.parent.name, module)
    direct = [t for t in tests if imports.search(texts[t])]
    if direct and not package:
        tests = direct
    expected = f"test_{module}"
    parent = source.parent.name
    qualified = {f"test_{parent}_{module}", f"test_{parent.removesuffix('s')}_{module}"}

    def relevance(candidate: str) -> int:
        stem = PurePosixPath(candidate).stem
        if stem in qualified:
            return 0
        if stem == expected:
            return 1
        if stem.startswith(f"{expected}_"):
            return 2
        if stem.endswith(f"_{module}") or (package and f"_{module}_" in stem):
            return 3
        return 4

    tests.sort(key=lambda candidate: (relevance(candidate), candidate))
    best = relevance(tests[0])
    return [t for t in tests if relevance(t) <= best + 1][: suite.max_test_files]


def select_tests(config: Config, suite: Suite, path: str) -> list[str]:
    """Repo-relative test files for ``path``, empty when nothing names it."""
    if suite.strategy == "stem":
        return _select_stem(config.root, suite, path)
    return _select_python(config.root, suite, path)


def build_test_command(config: Config, suite: Suite, tests: list[str]) -> tuple[str, Path]:
    """The suite's command with ``{tests}`` filled in, and the directory to run it from."""
    cwd = (config.root / suite.cwd).resolve()
    relative = [os.path.relpath(config.root / test, cwd) for test in tests]
    return fill(suite.command, "{tests}", relative), cwd
