"""Filling a placeholder in a shell command the developer wrote.

Each value is quoted with :func:`shlex.quote` before it goes in. That is only
safe where the placeholder stands unquoted: inside ``"..."`` the shell still
expands ``$(...)`` in the quoted value, so a file named ``$(id).py`` would run
``id``. A placeholder inside quotes is refused rather than filled.
"""

from __future__ import annotations

import shlex


class CommandTemplateError(ValueError):
    """A placeholder sits where its value would not be quoted safely."""


def fill(template: str, placeholder: str, values: list[str]) -> str:
    """``template`` with every unquoted ``placeholder`` replaced by ``values``, quoted."""
    replacement = " ".join(shlex.quote(value) for value in values)
    out: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(template):
        if template.startswith(placeholder, index):
            if quote is not None:
                raise CommandTemplateError(
                    f"{placeholder} is inside {quote}...{quote} in {template!r}. "
                    "Leave it unquoted: its value is quoted for the shell already."
                )
            out.append(replacement)
            index += len(placeholder)
            continue
        char = template[index]
        if char == "\\" and quote != "'":
            out.append(template[index : index + 2])
            index += 2
            continue
        if quote is None and char in "'\"":
            quote = char
        elif char == quote:
            quote = None
        out.append(char)
        index += 1
    return "".join(out)
