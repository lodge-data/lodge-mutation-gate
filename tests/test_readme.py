"""The README's examples, run as written, print what the README shows."""

from __future__ import annotations

import re
import shlex
import shutil
from pathlib import Path

import pytest
from conftest import git

from lodge_mutation_gate.cli import main

PACKAGE = Path(__file__).resolve().parent.parent
README = PACKAGE / "README.md"
DEMO = PACKAGE / "examples" / "demo"
DEMO_BASE_SOURCE = "def can_read(user, doc):\n    return True\n"


def _block(name: str) -> tuple[list[list[str]], str]:
    """The ``$`` commands and the expected output of a marked README block."""
    match = re.search(
        rf"<!-- readme-test: {name} -->\n```\n(.*?)```", README.read_text(), flags=re.S
    )
    assert match, f"README has no block marked {name}"
    lines = match.group(1).splitlines()
    commands = [shlex.split(line[2:]) for line in lines if line.startswith("$ ")]
    output = "\n".join(line for line in lines if not line.startswith("$ "))
    return commands, output + "\n"


def _demo_repo(tmp_path: Path) -> Path:
    root = tmp_path / "demo"
    shutil.copytree(DEMO, root)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")
    return root


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    assert argv[0] == "lodge-mutation-gate"
    main(argv[1:])
    return capsys.readouterr().out


def test_the_mutate_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commands, expected = _block("mutate")
    root = _demo_repo(tmp_path)
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "demo")
    # The README runs from a clone, where the demo sits in examples/demo.
    assert commands[0] == ["cd", "examples/demo"]
    monkeypatch.chdir(root)

    assert _run(commands[1], capsys) == expected


def test_the_gate_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commands, expected = _block("gate")
    root = _demo_repo(tmp_path)
    demo_source = (root / "src/app/access.py").read_text()
    (root / "src/app/access.py").write_text(DEMO_BASE_SOURCE)
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "base")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    (root / "src/app/access.py").write_text(demo_source)
    git(root, "commit", "-q", "-am", "add guards")
    monkeypatch.chdir(root)

    assert _run(commands[0], capsys) == expected
