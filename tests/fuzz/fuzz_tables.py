# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: Markdown table parsing, validation and fixing.

Run from the repository root::

    python tests/fuzz/fuzz_tables.py [libFuzzer options] [corpus dir ...]

The input is the raw bytes of a Markdown file. The contract checked,
in the code's own words:

* ``TableParser.parse_file`` -- "Raises: TableParseError: If file
  cannot be read or parsed". Any file either parses or raises
  ``TableParseError``; bytes that are not UTF-8 must raise it.
* ``TableParser._split_by_unescaped_pipes`` -- "Split text by pipes,
  but not escaped pipes or HTML entities". The cells of each row,
  rejoined with ``|``, give back the row between its outer pipes, and
  every pipe left inside a cell is escaped with a backslash.
* ``TableParser._find_and_parse_tables`` -- a table is a maximal run
  of consecutive lines that start and end with ``|`` (after
  surrounding whitespace), each row keeping its line verbatim.
* ``TableValidator.validate`` -- "Validate the table and return
  violations". It never raises.
* ``TableFixer.fix`` -- "Fix the table formatting. Returns: TableFix if
  changes were made, None otherwise". The fix keeps the row count, each
  row's cell count, each data cell's stripped content and each
  separator cell's alignment colons, measured against a copy taken
  before validating and fixing; it starts every row at column zero
  (where some row has a cell, as the validator measures from there) and
  gives every cell a space on both sides; fixing the fixed table again
  changes nothing. ``None`` means the table already has that layout,
  and the alignment below where it is claimed.
* Pipe alignment ("For MD060 compliance, we need to align pipes by
  display width") is claimed only where every row has the same cell
  count and every cell is printable ASCII without ``&``. HTML entities
  and wide or control characters are measured one way for the column
  width and another for the padding, so the fixer does not claim to
  align them; ragged rows keep their own cell counts.
"""

from __future__ import annotations

import copy
from pathlib import Path
import sys
import tempfile

if __name__ == "__main__":
    _ROOT = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(_ROOT / "src"), str(_ROOT)]

from markdown_table_fixer.exceptions import TableParseError  # noqa: E402
from markdown_table_fixer.models import (  # noqa: E402
    MarkdownTable,
    TableFix,
    TableViolation,
)
from markdown_table_fixer.table_fixer import TableFixer  # noqa: E402
from markdown_table_fixer.table_parser import TableParser  # noqa: E402
from markdown_table_fixer.table_validator import TableValidator  # noqa: E402
from tests.fuzz._support import require, seeded_argv  # noqa: E402

_SEPARATOR_CHARS = frozenset("-:|")
_ASCII_PRINTABLE = frozenset(chr(code) for code in range(0x20, 0x7F)) - {"&"}


def _file_lines(text: str) -> list[str]:
    """Split ``text`` into lines as universal-newline reading does."""
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalised.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _is_row(line: str) -> bool:
    """Return True when ``line`` starts and ends with a pipe."""
    stripped = line.strip()
    return len(stripped) >= 2 and stripped[0] == "|" and stripped[-1] == "|"


def _inner(line: str) -> str:
    """Return a row's text between its outer pipes."""
    return line.strip()[1:-1]


def _is_separator(line: str) -> bool:
    """Return True for a row of only dashes, colons, pipes and spaces."""
    inner = _inner(line)
    return (
        inner != ""
        and "-" in inner
        and all(char.isspace() or char in _SEPARATOR_CHARS for char in inner)
    )


def check_parse(text: str, tables: list[MarkdownTable]) -> None:
    """Check the tables parsed from ``text`` against the raw lines."""
    lines = _file_lines(text)
    claimed: set[int] = set()
    previous_end = 0
    for table in tables:
        require(
            previous_end < table.start_line <= table.end_line <= len(lines),
            f"table spans {table.start_line}-{table.end_line} of {len(lines)}",
        )
        require(
            previous_end == 0 or table.start_line > previous_end + 1,
            f"table at line {table.start_line} continues the one before it",
        )
        require(
            [row.line_number for row in table.rows]
            == list(range(table.start_line, table.end_line + 1)),
            "table rows are not its consecutive lines",
        )
        previous_end = table.end_line
        for row in table.rows:
            line = lines[row.line_number - 1]
            claimed.add(row.line_number)
            require(row.raw_line == line, f"row {row.line_number} altered")
            require(_is_row(line), f"line {row.line_number} is not a row")
            require(
                row.is_separator == _is_separator(line),
                f"line {row.line_number} separator flag wrong",
            )
            check_cells(_inner(line), [cell.content for cell in row.cells])
    for number, line in enumerate(lines, start=1):
        require(
            _is_row(line) == (number in claimed),
            f"line {number} table membership wrong",
        )


def check_cells(inner: str, contents: list[str]) -> None:
    """Check a row's cells against its text between the outer pipes."""
    require("|".join(contents) == inner, f"cells {contents!r} != {inner!r}")
    for index, content in enumerate(contents):
        for position, char in enumerate(content):
            require(
                char != "|" or (position > 0 and content[position - 1] == "\\"),
                f"cell {index} split off an unescaped pipe",
            )
        require(
            index == len(contents) - 1 or not content.endswith("\\"),
            f"cell {index} split an escaped pipe",
        )


def check_violations(violations: object) -> None:
    """Check ``validate`` returned a list of violations."""
    require(
        isinstance(violations, list)
        and all(isinstance(item, TableViolation) for item in violations),
        "validate did not return a list of violations",
    )


def _alignment_claimed(table: MarkdownTable) -> bool:
    """Return True when the fixer claims to align this table's pipes."""
    counts = {len(row.cells) for row in table.rows}
    return len(counts) == 1 and all(
        set(cell.content) <= _ASCII_PRINTABLE
        for row in table.rows
        for cell in row.cells
    )


def check_fix(
    table: MarkdownTable, fix: TableFix, fixed: MarkdownTable
) -> None:
    """Check a fix against its table and the re-parsed fixed content."""
    original = "\n".join(row.raw_line for row in table.rows)
    require(fix.original_content == original, "original content altered")
    require(fix.fixed_content != original, "fix returned unchanged content")
    require(
        (fix.start_line, fix.end_line) == (table.start_line, table.end_line),
        "fix moved the table",
    )
    fixed_lines = fix.fixed_content.split("\n")
    require(len(fixed_lines) == len(table.rows), "fix changed the row count")
    require(len(fixed.rows) == len(table.rows), "fixed rows did not re-parse")
    for before, after, line in zip(
        table.rows, fixed.rows, fixed_lines, strict=True
    ):
        require(after.raw_line == line, "fixed row did not re-parse verbatim")
        require(
            line.startswith("|") and line.endswith("|"),
            "fixed row lacks outer pipes",
        )
        require(
            before.is_separator == after.is_separator,
            "fix changed a row's kind",
        )
        require(
            len(before.cells) == len(after.cells),
            "fix changed a row's cell count",
        )
        for old, new in zip(before.cells, after.cells, strict=True):
            _check_cell_content(
                old.content.strip(), new.content.strip(), before.is_separator
            )
    check_formatted(fixed, aligned=_alignment_claimed(table))


def check_formatted(table: MarkdownTable, *, aligned: bool) -> None:
    """Check ``table`` has the spacing and alignment the fixer repairs.

    Every row starts with its pipe at column zero, where the validator
    expects it and the fixer writes it, unless no row has a cell to
    measure; every cell has a space on both sides; with ``aligned``,
    every column's cells have one length.
    """
    measured = any(row.cells for row in table.rows)
    for row in table.rows:
        require(
            not measured or row.raw_line.startswith("|"),
            f"row {row.line_number} does not start at column zero",
        )
        for cell in row.cells:
            require(
                cell.content.startswith(" ") and cell.content.endswith(" "),
                f"cell {cell.content!r} lacks surrounding spaces",
            )
    if aligned:
        for column in zip(*(row.cells for row in table.rows), strict=True):
            require(
                len({len(cell.content) for cell in column}) == 1,
                "column is not aligned",
            )


def _check_cell_content(old: str, new: str, separator: bool) -> None:
    """Check one cell's stripped content survived the fix."""
    if not separator:
        require(new == old, f"cell {old!r} became {new!r}")
        return
    dashes = new.removeprefix(":").removesuffix(":")
    require(
        dashes != "" and set(dashes) == {"-"},
        f"separator cell {new!r} is not dashes",
    )
    require(
        new.startswith(":") == old.startswith(":")
        and new.endswith(":") == old.endswith(":"),
        f"separator cell {old!r} lost its alignment as {new!r}",
    )


def check_idempotent(fix: TableFix | None) -> None:
    """Check fixing an already fixed table changes nothing."""
    require(fix is None, "fixing the fixed table changed it again")


def _parse(path: Path) -> list[MarkdownTable]:
    """Parse the tables in ``path``."""
    tables: list[MarkdownTable] = TableParser(path).parse_file()
    return tables


def test_one_input(data: bytes) -> None:
    """Run every table check on one Markdown file's bytes."""
    with tempfile.TemporaryDirectory(prefix="mdtf_fuzz_") as scratch:
        source = Path(scratch) / "input.md"
        source.write_bytes(data)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            try:
                _parse(source)
            except TableParseError:
                return
            require(False, "undecodable file parsed without TableParseError")
            return
        tables = _parse(source)
        check_parse(text, tables)
        for index, table in enumerate(tables):
            pristine = copy.deepcopy(table)
            check_violations(TableValidator(table).validate())
            fix = TableFixer(table).fix()
            if fix is None:
                check_formatted(pristine, aligned=_alignment_claimed(pristine))
                continue
            fixed_path = Path(scratch) / f"fixed_{index}.md"
            fixed_path.write_text(fix.fixed_content + "\n", encoding="utf-8")
            reparsed = _parse(fixed_path)
            require(len(reparsed) == 1, "fixed table re-parsed as many")
            check_parse(fix.fixed_content + "\n", reparsed)
            check_fix(pristine, fix, reparsed[0])
            check_violations(TableValidator(reparsed[0]).validate())
            check_idempotent(TableFixer(reparsed[0]).fix())


SEEDS: list[bytes] = [
    b"| a | b |\n| --- | --- |\n| 1 | 2 |\n",
    b"|Name|Type|\n|-|:-:|\n|foo|string|\n|barbaz|int|\n",
    b"Text\n\n| a | b |\n|---|---|\n| long cell | x |\n\nMore text\n",
    b"| left | centre | right |\n|:-----|:------:|------:|\n| 1 | 2 | 3 |\n",
    b"| a | b |\n| - |\n| 1 | 2 | 3 |\n| 4 |\n",
    b"| a \\| b | c |\n|---|---|\n| x &#124; y | z |\n",
    b"| a\\\\| b |\n|---|---|\n| \\| | \\\\ |\n",
    b"| &lt;tag&gt; | &amp; |\n|---|---|\n| <b> | & |\n",
    "| 名前 | 説明 |\n|---|---|\n| テスト | 😀 emoji |\n".encode(),
    "| a\u200b | e\u0301 |\n|---|---|\n| \u3000x | \xa0y |\n".encode(),
    b"  | indented | row |\n  |---|---|\n  | 1 | 2 |\n",
    b"  | a |\n| b |\n",
    b" ||\n",
    b"| a | b |\r\n|---|---|\r\n| 1 | 2 |\r\n| 3 |\r4 |\r\n",
    b"||\n| |\n|-|\n|:|\n|::|\n|\\|\n|\t|\n",
    b"|a||b|\n|---||---|\n||x||\n",
    b"| a | b |\n|---|---|\n\n| c |\n|---|\n| d |\n",
    b"\xef\xbb\xbf| bom | row |\n|---|---|\n",
    b"| tab\there | ctl\x01 |\n|---|---|\n| \x0b | \x0c |\n",
    b"| \xff invalid utf-8 |\n|---|\n",
    b"| a | \xed\xa0\x80 |\n|---|---|\n",
    b"| col |\n|---|\n" + (b"| " + b"x" * 300 + b" |\n") * 20,
    b"| "
    + b" | ".join(b"c%d" % index for index in range(120))
    + b" |\n|"
    + b"---|" * 120
    + b"\n",
]


def main() -> None:
    """Fuzz the table checks (see the module docstring)."""
    import atheris  # type: ignore[import-not-found,import-untyped]

    atheris.instrument_all()
    atheris.Setup(seeded_argv(sys.argv, SEEDS), test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
