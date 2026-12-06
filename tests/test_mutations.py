"""Every mutant still parses, so a failing test means the line mattered."""

from __future__ import annotations

from pathlib import Path

import pytest

from lodge_mutation_gate import mutation_for, source_lines, statement_lines
from lodge_mutation_gate.mutations import NOT_A_STATEMENT, line_offsets

PY = Path("module.py")
TS = Path("module.ts")


def _mutant(path: Path, source: str, line: int) -> str:
    mutation = mutation_for(path, source.encode(), line)
    assert mutation.source is not None, mutation.description
    return mutation.source.decode()


# --- Python ------------------------------------------------------------------------


def test_an_if_keeps_its_body_and_loses_its_condition() -> None:
    source = "def f(user):\n    if user is None:\n        return 0\n    return 1\n"

    assert _mutant(PY, source, 2) == "def f(user):\n    if False:\n        return 0\n    return 1\n"


def test_the_only_statement_of_a_block_becomes_pass_not_an_indentation_error() -> None:
    source = "def f(doc):\n    if doc:\n        return False\n    return True\n"

    mutated = _mutant(PY, source, 3)

    assert mutated == "def f(doc):\n    if doc:\n        pass\n    return True\n"
    compile(mutated, "<test>", "exec")


def test_a_multi_line_raise_is_replaced_whole_and_line_numbers_are_kept() -> None:
    source = (
        "def f(x):\n"
        "    if x:\n"
        "        raise ValueError(\n"
        '            "bad"\n'
        "        )\n"
        "    return x\n"
    )

    mutated = _mutant(PY, source, 3)

    assert mutated.splitlines()[2] == "        pass"
    assert mutated.count("\n") == source.count("\n")
    assert mutated.splitlines()[5] == "    return x"


def test_a_multi_line_condition_is_replaced_whole() -> None:
    source = "def f(a, b):\n    if (a and\n            b):\n        return 1\n    return 0\n"

    mutated = _mutant(PY, source, 2)

    assert "if (False" in mutated
    assert "a and" not in mutated
    compile(mutated, "<test>", "exec")


def test_an_elif_condition_is_replaced() -> None:
    source = "def f(x):\n    if x == 1:\n        return 1\n    elif x == 2:\n        return 2\n"

    assert "elif False:" in _mutant(PY, source, 4)


def test_a_one_line_guard_is_neutralised_by_its_condition() -> None:
    assert (
        _mutant(PY, "def f(x):\n    if x: return 1\n", 2) == "def f(x):\n    if False: return 1\n"
    )


def test_an_assert_becomes_pass() -> None:
    assert _mutant(PY, "def f(x):\n    assert x > 0\n", 2) == "def f(x):\n    pass\n"


def test_crlf_line_endings_survive_mutation() -> None:
    source = (
        "def f(x):\r\n    if x:\r\n        raise ValueError(\r\n            x)\r\n    return x\r\n"
    )

    mutated = _mutant(PY, source, 3)

    assert mutated == "def f(x):\r\n    if x:\r\n        pass\r\n\r\n    return x\r\n"


# Python ends a line at a lone \r and git does not, so here git's line 2 is
# Python's line 4, and the ``if`` must be found and spliced there.
LONE_CR = b"x = 1\ry = 2\n# note\rif x: z = 3\n"


def test_a_lone_carriage_return_splices_the_statement_on_the_line_git_names() -> None:
    mutation = mutation_for(PY, LONE_CR, 2)

    assert mutation.source == b"x = 1\ry = 2\n# note\rif False: z = 3\n"


def test_a_lone_carriage_return_numbers_statements_as_git_does() -> None:
    assert statement_lines(PY, LONE_CR) == frozenset({1, 2})


def test_the_first_of_two_python_lines_in_one_git_line_is_mutated() -> None:
    # Both statements start on git's line 1. The earlier one is neutralised.
    mutation = mutation_for(PY, b"if a: x = 1\rif b: y = 2\n", 1)

    assert mutation.source == b"if False: x = 1\rif b: y = 2\n"


def test_offsets_on_the_first_line_account_for_a_byte_order_mark() -> None:
    source = "\ufeffif True: x = 1\n"

    assert _mutant(PY, source, 1) == "\ufeffif False: x = 1\n"


def test_a_non_ascii_line_is_spliced_on_byte_offsets() -> None:
    source = 'def f(name):\n    if name == "café": return "ok"\n'

    assert _mutant(PY, source, 2) == 'def f(name):\n    if False: return "ok"\n'


def test_a_line_inside_an_expression_is_not_a_statement() -> None:
    source = "values = [\n    v\n    for v in range(3)\n    if v\n]\n"

    mutation = mutation_for(PY, source.encode(), 4)

    assert mutation.source is None
    assert mutation.description == NOT_A_STATEMENT
    assert statement_lines(PY, source.encode()) == frozenset({1})


def test_a_file_that_does_not_parse_has_no_mutant() -> None:
    mutation = mutation_for(PY, b"def f(:\n    return 1\n", 2)

    assert mutation.source is None
    assert "does not parse" in mutation.description


def test_a_non_utf8_python_source_is_refused() -> None:
    source = "# -*- coding: latin-1 -*-\nif True: x = 'é'\n".encode("latin-1")

    mutation = mutation_for(PY, source, 2)

    assert mutation.source is None
    assert "UTF-8" in mutation.description


# --- JavaScript-like text ------------------------------------------------------------


def test_an_if_condition_becomes_false_and_its_block_is_kept() -> None:
    source = "function f(user) {\n  if (!user.isAdmin) {\n    throw new Error('no');\n  }\n}\n"

    assert "  if (false) {\n    throw" in _mutant(TS, source, 2)


def test_a_multi_line_condition_is_replaced_whole_keeping_line_breaks() -> None:
    source = "if (\n  a &&\n  call(b, ')')\n) {\n  go();\n}\n"

    mutated = _mutant(TS, source, 1)

    assert mutated == "if (false\n\n\n) {\n  go();\n}\n"


def test_an_else_if_condition_is_replaced() -> None:
    source = "if (a) {\n  x();\n} else if (b) {\n  y();\n}\n"

    assert "} else if (false) {" in _mutant(TS, source, 3)


def test_a_return_becomes_an_empty_statement() -> None:
    source = "function f(x) {\n  if (x) return null;\n  return x;\n}\n"

    assert _mutant(TS, source, 3) == "function f(x) {\n  if (x) return null;\n  ;\n}\n"


def test_a_throw_spanning_lines_is_replaced_whole() -> None:
    source = "if (x)\n  throw new Error(\n    `bad ${x}`,\n  );\nnext();\n"

    assert _mutant(TS, source, 2) == "if (x)\n  ;\n\n\nnext();\n"


def test_a_statement_without_a_semicolon_ends_at_the_line_break() -> None:
    source = "function f(x) {\n  return x\n}\n"

    assert _mutant(TS, source, 2) == "function f(x) {\n  ;\n}\n"


def test_a_statement_continued_on_the_next_line_is_replaced_whole() -> None:
    source = "return a\n  .filter(Boolean)\n  .length\nnext()\n"

    assert _mutant(TS, source, 1) == ";\n\n\nnext()\n"


def test_a_leading_operand_is_removed_without_its_closing_bracket() -> None:
    source = "if (\n  user\n  && user.isAdmin\n) {\n  go();\n}\n"

    assert _mutant(TS, source, 3) == "if (\n  user\n  \n) {\n  go();\n}\n"


def test_a_leading_operand_stops_at_the_next_operator() -> None:
    source = "const ok = a\n  || b(c) || d;\n"

    assert _mutant(TS, source, 2) == "const ok = a\n  || d;\n"


def test_strings_and_comments_do_not_unbalance_brackets() -> None:
    source = 'if (x === ")" /* ( */) { // )\n  go();\n}\n'

    assert _mutant(TS, source, 1).startswith("if (false) { // )\n")


def test_an_unclosed_condition_has_no_mutant() -> None:
    mutation = mutation_for(TS, b"if (a &&\n  b {\n", 1)

    assert mutation.source is None
    assert "never close" in mutation.description


def test_a_statement_whose_brackets_never_balance_has_no_mutant() -> None:
    mutation = mutation_for(TS, b"return call(a, [b);\n", 1)

    assert mutation.source is None


def test_a_text_line_is_found_by_git_numbering_after_multi_byte_text() -> None:
    # The line starts after multi-byte characters and a lone \r, which git
    # does not count as a line break.
    source = "// caf\u00e9 \u2603\rmore\nreturn x;\n".encode()

    mutation = mutation_for(TS, source, 2)

    assert mutation.source == "// caf\u00e9 \u2603\rmore\n;\n".encode()


def test_text_mutation_round_trips_bytes_that_are_not_utf8() -> None:
    source = b"// \xff\nreturn x;\n"

    mutation = mutation_for(TS, source, 2)

    assert mutation.source == b"// \xff\n;\n"


# --- lines and statements -----------------------------------------------------------


def test_source_lines_split_on_newlines_only_as_git_does() -> None:
    assert source_lines(b"a\x0cb\nc") == ["a\x0cb", "c"]
    assert source_lines(b"a\rb\r\nc\n") == ["a\rb\r", "c"]
    assert source_lines(b"") == []


@pytest.mark.parametrize(
    ("source", "offsets"),
    [
        (b"", [0]),
        (b"a\n", [0, 2]),
        (b"a\nbc", [0, 2, 4]),
        (b"a\rb\r\nc\n", [0, 5, 7]),  # a lone \r ends no line, as in git
    ],
)
def test_line_offsets_count_lines_the_way_git_does(source: bytes, offsets: list[int]) -> None:
    assert line_offsets(source) == offsets


def test_only_python_files_say_where_statements_start() -> None:
    # Valid Python text, but a .js file is never read as Python.
    assert statement_lines(Path("module.js"), b"x = 1\n") is None
    assert statement_lines(PY, b"x = 1\ny = 2\n") == frozenset({1, 2})


def test_python_that_does_not_parse_has_no_known_statements() -> None:
    assert statement_lines(PY, b"def (\n") is None


def test_a_file_that_never_compiles_has_no_safe_mutant() -> None:
    # ast accepts a top-level return, the compiler does not, so neither
    # replacement of line 2 compiles.
    mutation = mutation_for(PY, b"return 1\nx = 2\n", 2)

    assert mutation.source is None
    assert mutation.description == "no replacement for it compiles"


def test_a_node_without_an_end_position_yields_no_splice() -> None:
    import ast

    from lodge_mutation_gate.mutations import _python_splices

    node = ast.Pass(lineno=1, col_offset=0, end_lineno=None, end_col_offset=None)

    assert list(_python_splices(b"x\n", node, b"pass", bom=False)) == []


def test_source_that_does_not_compile_is_reported_as_false() -> None:
    from lodge_mutation_gate.mutations import _compiles

    assert _compiles(b"def (") is False
    assert _compiles(b"x = 1\n") is True


# --- JavaScript-like text: statement ends ---------------------------------------------


@pytest.mark.parametrize(
    ("source", "line", "expected"),
    [
        # the last line has no newline after it
        ("a();\nb()", 2, "a();\n;"),
        # a semicolon ends the statement, the rest of the line stays
        ("a(); b()\n", 1, "; b()\n"),
        # a bracket in a // comment is not code
        ("foo() // (\nbar()\n", 1, ";\nbar()\n"),
        # a multi-line /* */ comment ends the statement and is kept whole
        ("a = 1 /* x\ny */\nb()\n", 1, ";/* x\ny */\nb()\n"),
        # ...unless the code after it carries the statement on
        ("a = 1 /* x\n */ + 2\nb()\n", 1, ";\n\nb()\n"),
        # an escaped quote does not end the string, so its ( is not code
        ("a('\\'(')\nb()\n", 1, ";\nb()\n"),
        # a quote left open stops at the line end instead of eating the file
        ('a("x\n)\nb()\n', 1, ";\n\nb()\n"),
        # a template literal spans lines
        ("a(`x\n)`)\nb()\n", 1, ";\n\nb()\n"),
        # a closing bracket with nothing open ends the statement inside a block
        ("f(() => {\n  a()\n})\n", 2, "f(() => {\n  ;\n})\n"),
        # ...also when it is on the statement's own line
        ("f(() => {\n  a() })\n", 2, "f(() => {\n  ;})\n"),
        # a line ending in an operator carries on to the next line
        ("a +\n  b\nc()\n", 1, ";\n\nc()\n"),
        # trailing whitespace does not hide the last real character
        ("x = 1 \t\ny()\n", 1, ";\ny()\n"),
        # a next line starting with . carries the statement on
        ("a\n  .b()\nc()\n", 1, ";\n\nc()\n"),
    ],
)
def test_text_statements_end_where_javascript_ends_them(
    source: str, line: int, expected: str
) -> None:
    assert _mutant(TS, source, line) == expected


@pytest.mark.parametrize(
    ("source", "line"),
    [
        ("a(]\n", 1),  # mismatched brackets
        ("a(\n", 1),  # never closed before the end of the file
        ("a('x", 1),  # an unterminated string at the end of the file
    ],
)
def test_a_text_statement_whose_brackets_never_balance_has_no_mutant(
    source: str, line: int
) -> None:
    mutation = mutation_for(TS, source.encode(), line)

    assert mutation.source is None
    assert mutation.description == "the statement's brackets never balance"


@pytest.mark.parametrize("source", ["if (a]) {\n}\n", "if (a\n"])
def test_an_if_whose_condition_never_closes_has_no_mutant(source: str) -> None:
    mutation = mutation_for(TS, source.encode(), 1)

    assert mutation.source is None
    assert mutation.description == "its condition's parentheses never close"


# --- JavaScript-like text: leading && and || operands ---------------------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("f(a\n  && b)\n", "f(a\n  )\n"),  # ends at the bracket that closes around it
        ("x = a\n  && b ? c : d\n", "x = a\n  ? c : d\n"),  # ends at a ternary ?
        ("x = a\n  && b?.c\n", "x = a\n  \n"),  # ?. is optional chaining, not a ternary
        ("x = a\n  && b", "x = a\n  "),  # runs to the end of the file
    ],
)
def test_a_leading_operand_is_removed_up_to_where_it_ends(source: str, expected: str) -> None:
    assert _mutant(TS, source, 2) == expected
