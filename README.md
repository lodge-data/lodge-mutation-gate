# lodge-mutation-gate

[![PyPI](https://img.shields.io/pypi/v/lodge-mutation-gate)](https://pypi.org/project/lodge-mutation-gate/)
[![Python](https://img.shields.io/pypi/pyversions/lodge-mutation-gate)](https://pypi.org/project/lodge-mutation-gate/)
[![ci](https://github.com/lodge-data/lodge-mutation-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/lodge-data/lodge-mutation-gate/actions/workflows/ci.yml)
[![license: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

Fail a pull request when deleting a check it adds breaks no test.

A green suite says the tests ran. It does not say they would notice if the code
were wrong, and the gap is widest where it matters most: a permission check, an
origin check, a bounds check. Those are one line. They attract a unit test on
the helper, and often nothing at all covers the call site. Code written by
agents makes this worse, because "add a guard and a test for it" is easy to do
in a way that tests the wrong thing.

`lodge-mutation-gate gate` reads your diff, finds the guard-shaped lines it
adds (`if`, `return`, `raise`, `throw`, `assert`, and lines that start with
`&&` or `||`), neutralises each one in turn, and runs only the tests that
plausibly cover that file. If the tests still pass, the line is held in place
by nothing, and the gate fails.

On a branch that adds the guards in
[`examples/demo/src/app/access.py`](examples/demo/src/app/access.py):

<!-- readme-test: gate -->
```
$ lodge-mutation-gate gate --base origin/main
  killed   src/app/access.py:2  if user is None:
  killed   src/app/access.py:3  raise PermissionError("anonymous")
  SURVIVED src/app/access.py:4  if doc.get("archived"):
  SURVIVED src/app/access.py:5  return False

2 newly added guard line(s) are not covered. Neutralising them fails no test. Add a test at the call site, or mark the line `mutation-gate: uncovered` to say so deliberately.
```

Only lines the change introduced are mutated, so the cost scales with the diff
and old gaps are never blamed on a new PR. A dozen mutants against a focused
test selection is seconds to a few minutes.

It runs in [Lodge](https://lodgelabs.ai)'s CI on every pull request, where it
catches access checks that shipped with a test of their helper and nothing at
their call site.

## Install

```bash
pip install lodge-mutation-gate
```

Python 3.10+, no dependencies beyond `tomli` on 3.10. Needs `git`. Runs on
Linux and macOS, because it stops a hung test run by killing its process group.

## Configure

Add a `[tool.mutation-gate]` table to `pyproject.toml` at the repository root.
Each suite claims the changed files its `source` regex matches, picks test
files, and runs `command` from `cwd` with `{tests}` replaced.

```toml
[tool.mutation-gate]
max-mutants = 12
exclude = '(\.test\.[jt]sx?$|(^|/)tests?/|_test\.py$)'

[[tool.mutation-gate.suites]]
name = "python"
source = '^src/.*\.py$'
strategy = "python"
tests-dir = "tests"
command = "python -m pytest -q -x {tests}"

[[tool.mutation-gate.suites]]
name = "web"
source = '^web/src/.*\.tsx?$'
strategy = "stem"
tests-dir = "web/src"
cwd = "web"
command = "npx vitest run {tests}"
check = "npx tsc --noEmit -p ."
```

See [`examples/pyproject.toml`](examples/pyproject.toml).

| Key | Meaning |
| --- | --- |
| `max-mutants` | Cap on mutants per run (default 12). Each one is a test run. |
| `timeout` | Seconds per test run. Default five times the unmutated run, and at least 60. |
| `exclude` | Regex of paths never mutated, such as tests and generated code. |
| `opt-out-marker` | Text that exempts a line (default `mutation-gate: uncovered`). |
| `suites[].source` | Regex of repo-relative paths this suite owns. First match wins. |
| `suites[].strategy` | `python` or `stem`, below. |
| `suites[].tests-dir` | Where test files live, repo-relative. |
| `suites[].test-file` | Regex for test file paths. Defaults suit pytest and vitest/jest. |
| `suites[].command` | Shell command, must contain `{tests}`. Paths are relative to `cwd`, and each is quoted for the shell, so leave `{tests}` unquoted: a placeholder inside quotes is refused. |
| `suites[].cwd` | Directory to run it in (default the repo root). |
| `suites[].max-test-files` | Test files per command (default 3 for python, 6 for stem). |
| `suites[].check` | Command that must pass on each mutant before its tests run, such as a type check. `{file}` is the mutated file, relative to `cwd`, quoted for the shell, so leave it unquoted. |

**`stem`** selects test files whose text mentions the changed file's name
without extension. That fits JavaScript and TypeScript, where tests import by
relative path.

**`python`** selects test files that mention the module name, keeps only those
that import its dotted path when any do, and ranks by file name:
`test_<package>_<module>`, then `test_<module>`, then `test_<module>_*`, then
`*_<module>`. A module named `dispatch` selects `test_notification_dispatch.py`,
not every test that says "dispatch". A private module such as `_match.py` is
reached through the package that re-exports it, so it selects every test that
imports the package, with tests importing the module itself first.

## How a line is mutated

Deleting a line often breaks the file instead of removing a check: drop
`if user is None:` and the body under it is an IndentationError. That fails
every test without any test noticing the missing guard, so a mutant like that
is never run. The line's statement is neutralised instead, and the file still
parses.

- **Python** is read with `ast`. An `if` or `while` keeps its body and its
  condition becomes `False`. Any other statement becomes `pass`. Multi-line
  statements are replaced whole, and every mutant must compile.
- **Other files** are read as JavaScript-like source, with C-style strings and
  comments. An `if (...)` condition becomes `false`. A line starting with `&&`
  or `||` loses that operand. Any other statement becomes the empty statement
  `;`. Brackets are matched across lines. Set `check` to reject a mutant that
  does not type-check or build.

Line breaks and line endings are kept, and the file is restored byte for byte
after every mutant.

## Verdicts

| Verdict | Meaning |
| --- | --- |
| `killed` | The test command exited 1, the code pytest, vitest, jest and mocha use for failing tests. The line is covered. |
| `SURVIVED` | The tests passed with the line neutralised. Nothing covers it. |
| `ERROR` | The tests failed some other way, such as pytest exiting 2 because collection failed. |
| `TIMEOUT` | The run passed `timeout` and its whole process group was stopped. |
| `INVALID` | No mutant that parses exists, or `check` rejected it, so the tests were not run. |

Only `killed` proves coverage. The gate lists `ERROR`, `TIMEOUT` and `INVALID`
lines as `unproven`. A guard-shaped line that is not a statement of its own,
such as the `if` clause of a multi-line comprehension, is not a candidate at
all.

## Opting a line out

Some guards are deliberately covered only by integration tests. Say so on the
line, where a reviewer sees it:

```python
if not settings.enabled:  # mutation-gate: uncovered (exercised by the e2e suite)
```

## Exit codes

`0` every mutant was killed or there was nothing to check. `1` a mutant
survived. `2` coverage could not be established, for example because the
selected suite already fails unmutated, a source file has uncommitted
changes, or a mutant errored, timed out or could not be built. A gate that
cannot run never reports success.

Everything the gate reports goes to stdout in order. stderr carries only the
reason a run could not start.

## One file by hand

From a clone of this repository, with `pytest` installed:

<!-- readme-test: mutate -->
```
$ cd examples/demo
$ lodge-mutation-gate mutate --file src/app/access.py --contains archived --test "python -m pytest -q tests"
baseline: running the suite unmutated, then once per mutant
  SURVIVED line 4: if doc.get("archived"):

1 mutant(s) survived. Nothing covers these lines.
```

`--line` picks one line instead of `--contains`, and `--timeout` and `--check`
work as in the configuration. The file is rewritten in place and always
restored, including on Ctrl-C, SIGTERM and SIGHUP. It refuses a file with
uncommitted changes unless you pass `--force`, because a hard kill (SIGKILL)
mid-run would leave the mutant on disk over your edits.

## In CI

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- run: pip install lodge-mutation-gate
- run: lodge-mutation-gate gate --base origin/${{ github.base_ref }}
```

## Develop

```bash
pip install -e '.[dev]'
pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## From Lodge

`lodge-mutation-gate` is maintained by [Lodge](https://lodgelabs.ai), which
runs it in production. Lodge's other open-source pieces:

- [`lodge-egress`](https://github.com/lodge-data/lodge-egress): SSRF-safe outbound HTTP
- [`lodge-verbatim`](https://github.com/lodge-data/lodge-verbatim): prove a quoted passage is really in its source
- [`lodge-linkage`](https://github.com/lodge-data/lodge-linkage): Fellegi-Sunter record linkage with an undecided band
- [`gpu-graph`](https://github.com/lodge-data/gpu-graph): million-node graphs in the browser,
  live in the [quantum exposure map](https://quantum.lodgelabs.ai)

## License

Apache-2.0
