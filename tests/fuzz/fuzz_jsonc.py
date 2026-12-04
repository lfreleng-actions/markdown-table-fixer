# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: markdownlint JSONC comment stripping and MD013 lookup.

Run from the repository root::

    python tests/fuzz/fuzz_jsonc.py [libFuzzer options] [corpus dir ...]

The input is the bytes of a ``.markdownlint.jsonc`` file. The contract
checked, in the code's own words:

* ``cli._strip_jsonc_line_comments`` -- "A naive ``//`` split corrupts
  values such as URLs (``"https://..."``); this walks each line and
  only treats ``//`` as a comment when it is outside a double-quoted
  string." So JSON text, which has no comments, comes back unchanged
  whatever its strings hold: an input that is JSON as given, escaped
  ``\\/`` included, and every spelling built here. A ``//`` comment
  planted after each line of JSON is removed and nothing else is.
  Stripping twice gives the same text as stripping once.
* ``cli._extract_md013_line_length`` -- "Return the MD013 line_length
  from a markdownlint config, if set", typed ``int | None``. On any
  config, it never raises and returns the integer configured under
  ``MD013.line_length``, or ``None``. A JSON ``true`` is not a line
  length, though Python counts ``bool`` as ``int``.

``FileFixer._remove_jsonc_comments`` and the regular expression in
``PRFixer`` are two more implementations of the same stripping; this
harness does not drive them.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

if __name__ == "__main__":
    _ROOT = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(_ROOT / "src"), str(_ROOT)]

from markdown_table_fixer.cli import (  # noqa: E402
    _extract_md013_line_length,
    _strip_jsonc_line_comments,
)
from tests.fuzz._support import require, seeded_argv  # noqa: E402


def check_unchanged(text: str, stripped: str) -> None:
    """Check stripping left comment-free JSON text as it was."""
    require(stripped == text, f"JSON {text!r} stripped to {stripped!r}")


def check_planted_comments(lines: list[str], stripped: str) -> None:
    """Check ``line // comment`` lines strip back to ``line `` exactly."""
    expected = "\n".join(f"{line} " for line in lines)
    require(stripped == expected, f"comments stripped to {stripped!r}")


def check_idempotent(once: str, twice: str) -> None:
    """Check stripping already stripped text changes nothing."""
    require(twice == once, f"second strip gave {twice!r}, not {once!r}")


def expected_line_length(config: object) -> int | None:
    """Derive the configured MD013 line length straight from ``config``."""
    rule = config.get("MD013") if isinstance(config, dict) else None
    value = rule.get("line_length") if isinstance(rule, dict) else None
    return value if type(value) is int else None


def check_line_length(expected: int | None, result: object) -> None:
    """Check the extracted line length is exactly the expected one."""
    require(
        type(result) is type(expected) and result == expected,
        f"line_length {result!r}, expected {expected!r}",
    )


def _encodings(value: object, indents: tuple[int | None, ...]) -> list[str]:
    """Return the JSON spellings of ``value`` the checks use.

    The harness's own encoder can hit Python's recursion limit on a
    deeply nested value it decoded; such a value has no spelling here
    and is skipped, since the code under test never sees it. Indenting
    such a value grows its spelling with the square of its depth, so
    only the shallow values built here are indented.
    """
    spellings: list[str] = []
    for ensure_ascii in (True, False):
        for indent in indents:
            try:
                spellings.append(
                    json.dumps(value, ensure_ascii=ensure_ascii, indent=indent)
                )
            except RecursionError:
                continue
    return spellings


def _decode(text: str) -> tuple[bool, object]:
    """Decode JSON ``text`` with the standard library, as production does.

    The harness parses its own input here; a value that is not JSON, or
    that Python's decoder refuses, has no config to check.
    """
    try:
        return True, json.loads(text)
    except (ValueError, RecursionError):
        return False, None


def _check_config(config: object) -> None:
    """Check the MD013 lookup on one decoded config."""
    check_line_length(
        expected_line_length(config), _extract_md013_line_length(config)
    )


def test_one_input(data: bytes) -> None:
    """Run every JSONC check on one input."""
    text = data.decode("utf-8", "surrogateescape")
    once = _strip_jsonc_line_comments(text)
    check_idempotent(once, _strip_jsonc_line_comments(once))
    raw_decoded, raw_value = _decode(text)
    if raw_decoded:
        check_unchanged(text, once)
    decoded, config = _decode(once)
    if decoded:
        _check_config(config)

    comment = text.replace("\n", " ")
    length = int.from_bytes(data[:8], "little", signed=True)
    values: list[object] = [
        text,
        {"url": f"https://{text}", "path": f"//{text}"},
        {"MD013": {"line_length": length}},
        {"MD013": {"line_length": bool(length)}},
        {"MD013": {"line_length": float(length)}},
        {"MD013": {"line_length": text}},
        {"MD013": [length]},
    ]
    spellings = [
        spelling
        for value in values
        for spelling in _encodings(value, (None, 2))
    ]
    if raw_decoded:
        values.append(raw_value)
        spellings.extend(_encodings(raw_value, (None,)))
    for value in values:
        _check_config(value)
    for spelling in spellings:
        check_unchanged(spelling, _strip_jsonc_line_comments(spelling))
        lines = spelling.split("\n")
        planted = "\n".join(f"{line} // {comment}" for line in lines)
        stripped = _strip_jsonc_line_comments(planted)
        check_planted_comments(lines, stripped)
        decoded, reread = _decode(stripped)
        require(decoded, "stripped JSONC no longer parses")
        _check_config(reread)


SEEDS: list[bytes] = [
    b'{"MD013": {"line_length": 120}}',
    b'{\n  // comment\n  "MD013": {"line_length": 100}, // trailing\n}',
    b'{"url": "https://example.com/a//b"} // real comment',
    b'{"url": "https:\\/\\/example.com\\/a"}',
    b'{"text": "He said \\"hi\\" // not a comment"} // comment',
    b'{"path": "C:\\\\dir\\\\"} // comment after escaped backslash',
    b'{"MD013": {"line_length": true}}',
    b'{"MD013": {"line_length": 1e2}, "MD060": false}',
    b'{"MD013": {"line_length": "80"}}',
    b'{"MD013": false}',
    b'[{"MD013": {"line_length": 80}}]',
    b'{"MD013": {"line_length": -1}}',
    b'{"MD013": {"line_length": 99999999999999999999999999999}}',
    b'"unterminated // string\n"next line" // comment',
    b'{"a": "\\u2028\\ud800"} // \xff\xfe',
    b"\xed\xa0\x80 // lone surrogate bytes\n// \xc3\x28",
    b"{" * 600 + b"}" * 600,
    b"[" * 2000 + b"]" * 2000,
    b'{"k": "' + b"/" * 2000 + b'"} //' + b"/" * 2000,
]


def main() -> None:
    """Fuzz the JSONC checks (see the module docstring)."""
    import atheris  # type: ignore[import-not-found,import-untyped]

    atheris.instrument_all()
    atheris.Setup(seeded_argv(sys.argv, SEEDS), test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
