"""Turn one line of a source file into a mutant that still parses.

Deleting a line naively breaks the file as often as it removes a check: drop
``if user is None:`` and the indented body below it is an IndentationError.
A suite that fails to import is not a test noticing the missing guard, so a
mutant like that would be counted as covered when nothing covers it.

So the line's statement is neutralised instead of deleted:

- Python is read with :mod:`ast`. An ``if`` or ``while`` keeps its body and has
  its condition replaced with ``False``. Any other statement (``return``,
  ``raise``, ``assert``, an expression) is replaced with ``pass``. Every mutant
  is compiled before it is run, and one that does not compile is not run.
- Other files are treated as JavaScript-like source (C-style strings and
  comments, brackets). An ``if (...)`` condition becomes ``false``, a line
  that starts with ``&&`` or ``||`` loses that operand, and any other statement
  becomes the empty statement ``;``. Brackets are matched across lines, so a
  condition or statement spanning several lines is replaced whole.

Line breaks inside the replaced span are kept, so every other line keeps its
number and the file keeps its line endings.
"""

from __future__ import annotations

import ast
import bisect
import io
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

PYTHON_SUFFIXES = frozenset({".py"})
NOT_A_STATEMENT = "no statement starts on this line"

_UTF8 = frozenset({"utf-8", "utf-8-sig"})
_OPEN = "([{"
_CLOSE = ")]}"
_PAIR = dict(zip(_CLOSE, _OPEN, strict=True))
_JS_IF = re.compile(r"(?:\}\s*)?(?:else\s+)?if\s*\(")
# A line ending in one of these, or a next line starting with one, continues
# the statement rather than ending it.
_CONTINUES = set(",+-*/%=&|^<>!?:.(")
_STARTS_CONTINUATION = set(".?:&|+*/%=<>^")
_NEWLINE = re.compile(b"\n")
# Python's tokenizer ends a line at a carriage return that no line feed follows.
_LONE_CR = re.compile(b"\r(?!\n)")


@dataclass(frozen=True)
class Mutation:
    """The mutated file, or ``None`` with the reason no safe mutant exists."""

    source: bytes | None
    description: str


def mutation_for(path: Path, source: bytes, line: int) -> Mutation:
    """The mutant that neutralises the statement starting on ``line`` (1-indexed)."""
    if path.suffix in PYTHON_SUFFIXES:
        return _python_mutation(source, line)
    return _text_mutation(source, line)


def line_offsets(source: bytes) -> list[int]:
    """Where each line starts, then where the last one ends, numbered the way git does.

    A line ends at ``\\n`` only. ``str.splitlines`` would also end one at a form
    feed or a Unicode separator, and ``bytes.splitlines`` at a lone ``\\r``, and
    the numbers would drift from the diff's. Line ``n`` is
    ``source[offsets[n - 1] : offsets[n]]``, its ``\\n`` included, so a file has
    ``len(offsets) - 1`` lines.
    """
    offsets = [0, *(match.end() for match in _NEWLINE.finditer(source))]
    if offsets[-1] != len(source):
        offsets.append(len(source))
    return offsets


def source_lines(source: bytes) -> list[str]:
    """The file's lines without their ``\\n``, numbered as :func:`line_offsets` numbers them."""
    return [
        source[start:end].removesuffix(b"\n").decode("utf-8", "replace")
        for start, end in pairwise(line_offsets(source))
    ]


def statement_lines(path: Path, source: bytes) -> frozenset[int] | None:
    """The lines a statement starts on, or ``None`` when that cannot be told.

    A line such as the ``if`` clause of a multi-line comprehension reads like a
    guard but is part of an expression. Only Python can be told apart, so other
    files, and Python that does not parse, answer ``None``.
    """
    if path.suffix not in PYTHON_SUFFIXES:
        return None
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    return frozenset(line for line, _statement in _statements(source, tree))


# --- Python ----------------------------------------------------------------------


def _python_mutation(source: bytes, line: int) -> Mutation:
    encoding = tokenize.detect_encoding(io.BytesIO(source).readline)[0]
    if encoding not in _UTF8:
        return Mutation(None, f"only UTF-8 Python source can be mutated, not {encoding}")
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as exc:
        return Mutation(None, f"the file does not parse: {exc}")
    statement = _first_statement_at(source, tree, line)
    if statement is None:
        return Mutation(None, NOT_A_STATEMENT)
    if isinstance(statement, (ast.If, ast.While)):
        target: ast.stmt | ast.expr = statement.test
        replacement, description = b"False", "condition replaced with False"
    else:
        target = statement
        replacement, description = b"pass", "statement replaced with pass"
    bom = encoding == "utf-8-sig"
    for candidate in _python_splices(source, target, replacement, bom=bom):
        if _compiles(candidate):
            return Mutation(candidate, description)
    return Mutation(None, "no replacement for it compiles")


def _python_line_offsets(source: bytes) -> list[int]:
    """:func:`line_offsets` as Python's tokenizer counts lines, which ``ast`` numbers by.

    It also ends a line at a lone ``\\r``. Swapping each for a ``\\n`` keeps every
    byte where it is, so the offsets index ``source`` itself.
    """
    return line_offsets(_LONE_CR.sub(b"\n", source))


def _statements(source: bytes, tree: ast.AST) -> Iterator[tuple[int, ast.stmt]]:
    """Every statement in ``tree``, with the line, as git numbers it, that it starts on.

    Every line Python counts lies inside one git line, so where it starts says
    which.
    """
    git_offsets = line_offsets(source)
    python_offsets = _python_line_offsets(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt):
            yield bisect.bisect_right(git_offsets, python_offsets[node.lineno - 1]), node


def _first_statement_at(source: bytes, tree: ast.AST, line: int) -> ast.stmt | None:
    found = [node for start, node in _statements(source, tree) if start == line]
    return min(found, key=lambda node: (node.lineno, node.col_offset), default=None)


def _python_splices(
    source: bytes, node: ast.stmt | ast.expr, replacement: bytes, *, bom: bool
) -> Iterator[bytes]:
    """The file with ``node`` replaced, keeping its line breaks first, then without."""
    start_line, end_line = node.lineno, node.end_lineno
    start_col, end_col = node.col_offset, node.end_col_offset
    if end_line is None or end_col is None:
        return
    # ast offsets are UTF-8 byte offsets into the decoded text, which on the
    # first line of a file with a byte order mark sit after the mark.
    if bom:
        start_col += 3 if start_line == 1 else 0
        end_col += 3 if end_line == 1 else 0
    line_starts = _python_line_offsets(source)
    start = line_starts[start_line - 1] + start_col
    end = line_starts[end_line - 1] + end_col
    breaks = bytes(byte for byte in source[start:end] if byte in b"\r\n")
    if breaks:
        yield source[:start] + replacement + breaks + source[end:]
    yield source[:start] + replacement + source[end:]


def _compiles(source: bytes) -> bool:
    try:
        compile(source, "<mutant>", "exec", dont_inherit=True)
    except (SyntaxError, ValueError):
        return False
    return True


# --- JavaScript-like text ---------------------------------------------------------


def _text_mutation(source: bytes, line: int) -> Mutation:
    # surrogateescape round-trips any bytes, so a file that is not valid UTF-8
    # is still restored and mutated byte for byte outside the replaced span.
    text = source.decode("utf-8", "surrogateescape")
    offsets = line_offsets(source)
    line_start = _text_index(source, offsets[line - 1])
    line_end = _text_index(source, offsets[line])
    body = text[line_start:line_end]
    start = line_start + len(body) - len(body.lstrip())
    rest = text[start:line_end]

    condition = _JS_IF.match(rest)
    if condition is not None:
        opening = start + condition.end() - 1
        closing = _matching_close(text, opening)
        if closing is None:
            return Mutation(None, "its condition's parentheses never close")
        return _replaced(text, opening + 1, closing, "false", "condition replaced with false")

    if rest.startswith(("&&", "||")):
        end = _operand_end(text, start + 2)
        return _replaced(text, start, end, "", "operand removed")

    statement_end = _statement_end(text, start)
    if statement_end is None:
        return Mutation(None, "the statement's brackets never balance")
    return _replaced(text, start, statement_end, ";", "statement replaced with ;")


def _text_index(source: bytes, offset: int) -> int:
    """The index in the decoded text of the line starting at byte ``offset``.

    A line starts after a ``\\n``, which no multi-byte sequence contains, so the
    bytes before it decode to exactly the text before it.
    """
    return len(source[:offset].decode("utf-8", "surrogateescape"))


def _replaced(text: str, start: int, end: int, replacement: str, description: str) -> Mutation:
    breaks = "".join(char for char in text[start:end] if char in "\r\n")
    mutated = text[:start] + replacement + breaks + text[end:]
    return Mutation(mutated.encode("utf-8", "surrogateescape"), description)


def _code(text: str, start: int) -> Iterator[tuple[int, str]]:
    """Characters from ``start`` that are code, skipping strings and comments.

    Line breaks are always yielded, including the one that ends a ``//``
    comment, because statement boundaries depend on them. A ``/* */`` comment
    that spans lines ends a statement the way a line break does, so it is
    yielded once, as a ``\\n`` at its first character: a statement then ends
    before the comment and the comment is never cut in half.
    """
    index, length = start, len(text)
    while index < length:
        char = text[index]
        if char in "'\"`":
            index = _string_end(text, index)
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index)
            index = length if newline == -1 else newline
            continue
        if text.startswith("/*", index):
            close = text.find("*/", index + 2)
            comment = text[index : length if close == -1 else close + 2]
            if "\n" in comment:
                yield index, "\n"
            index += len(comment)
            continue
        yield index, char
        index += 1


def _string_end(text: str, start: int) -> int:
    """The index just past the string literal opening at ``start``."""
    quote, index = text[start], start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        if char == "\n" and quote != "`":
            # Only template literals span lines. Stopping here keeps a stray
            # apostrophe from swallowing the rest of the file.
            return index
        index += 1
    return index


def _matching_close(text: str, opening: int) -> int | None:
    """The index of the bracket closing the one at ``opening``, or ``None`` if none does."""
    stack: list[str] = []
    closing = None
    for index, char in _code(text, opening):
        if char in _OPEN:
            stack.append(char)
        elif char in _CLOSE:
            if not stack or stack.pop() != _PAIR[char]:
                break
            if not stack:
                closing = index
                break
    return closing


def _operand_end(text: str, start: int) -> int:
    """Where the operand after a leading ``&&`` or ``||`` ends."""
    depth = 0
    for index, char in _code(text, start):
        if char in _OPEN:
            depth += 1
        elif char in _CLOSE:
            if depth == 0:
                return index
            depth -= 1
        elif depth == 0:
            if char in "\r\n;,:" or text.startswith(("&&", "||", "??"), index):
                return index
            if char == "?" and not text.startswith("?.", index):
                return index
    return len(text)


def _statement_end(text: str, start: int) -> int | None:
    """Where the statement starting at ``start`` ends, or ``None`` if it never balances."""
    stack: list[str] = []
    last = ""
    for index, char in _code(text, start):
        if char in _OPEN:
            stack.append(char)
        elif char in _CLOSE:
            if not stack:
                return index
            if stack.pop() != _PAIR[char]:
                return None
        elif not stack and char == ";":
            return index + 1
        elif not stack and char in "\r\n":
            if last not in _CONTINUES and not _next_line_continues(text, index):
                return index
        if not char.isspace():
            last = char
    return len(text) if not stack else None


def _next_line_continues(text: str, newline: int) -> bool:
    """Whether the code after the break or multi-line comment at ``newline`` continues it."""
    # The break itself is yielded first, as whitespace, so it is passed over.
    code = (char for _index, char in _code(text, newline) if not char.isspace())
    return next(code, "") in _STARTS_CONTINUATION
