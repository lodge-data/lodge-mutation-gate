# Changelog

All notable changes to lodge-mutation-gate are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [0.1.0] - Unreleased

First public release.

### Added

- `lodge-mutation-gate gate`: neutralise each guard-shaped line a change adds and fail when no test notices.
- `lodge-mutation-gate mutate`: the same for chosen lines of one file.
- Mutants always parse: Python through `ast` (conditions become `False`, statements `pass`, each mutant compiled), other files through a bracket-aware JavaScript-like rewrite, with an optional per-suite `check` command.
- Verdicts `killed`, `SURVIVED`, `ERROR`, `TIMEOUT` and `INVALID`. Only exit code 1 counts as a kill, so a collection or import failure never passes for coverage.
- Per-mutant timeout (`timeout`, `--timeout`) that stops the test command's whole process group.
- Files are restored byte for byte (line endings, mode) after every mutant and on SIGINT, SIGTERM and SIGHUP.
- Every mutant and every restore is dated at least two seconds after the previous write, so no mtime-keyed cache (Python's `__pycache__`, `make`) reuses a result from another version of the file. A same-length mutant such as `x < 0` to `False` would otherwise run the original's bytecode and survive.
- `{tests}` and `{file}` are filled with shell-quoted paths, and a placeholder written inside quotes is refused, because the shell would still expand `$(...)` in a file name there.
- Test selection by module name (`python`) or file stem (`stem`), configured in `[tool.mutation-gate]`.
