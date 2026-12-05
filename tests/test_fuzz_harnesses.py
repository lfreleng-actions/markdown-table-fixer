# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Replay the fuzz seeds and prove each fuzz oracle can fail."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import TYPE_CHECKING

import pytest

from markdown_table_fixer.cli import _strip_jsonc_line_comments
from markdown_table_fixer.models import TableCell, TableFix, TableRow
from markdown_table_fixer.table_fixer import TableFixer
from markdown_table_fixer.table_parser import TableParser
from tests.fuzz import _support, fuzz_jsonc, fuzz_names, fuzz_tables
from tests.fuzz._support import ContractViolationError, seeded_argv

if TYPE_CHECKING:
    from types import ModuleType

    from markdown_table_fixer.models import MarkdownTable

HARNESSES = (fuzz_tables, fuzz_jsonc, fuzz_names)
REPO_ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which("git")


@pytest.mark.parametrize(
    ("harness", "seed"),
    [
        pytest.param(harness, seed, id=f"{harness.__name__}-{index}")
        for harness in HARNESSES
        for index, seed in enumerate(harness.SEEDS)
    ],
)
def test_seed_holds(harness: ModuleType, seed: bytes) -> None:
    """Every seed passes every check of its harness."""
    harness.test_one_input(seed)


@pytest.mark.skipif(
    GIT is None or not (REPO_ROOT / ".git").exists(),
    reason="needs a git checkout to list tracked files",
)
def test_only_harnesses_load_the_engine() -> None:
    """Exactly the harness files carry the fuzz job's discovery text."""
    assert GIT is not None
    tracked = subprocess.run(
        [GIT, "ls-files", "-z", "--", "*.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout.split(b"\0")
    marker = b"import " + b"atheris"
    found = {
        name.decode()
        for name in tracked
        if name and marker in (REPO_ROOT / name.decode()).read_bytes()
    }
    assert found == {
        "tests/fuzz/fuzz_jsonc.py",
        "tests/fuzz/fuzz_names.py",
        "tests/fuzz/fuzz_tables.py",
    }


def test_seeded_argv_appends_seed_dir() -> None:
    """Without an input file, the seeds go in a directory after the rest."""
    argv = seeded_argv(["harness.py", "-runs=0", "corpus"], [b"a", b"bc"])
    assert argv[:3] == ["harness.py", "-runs=0", "corpus"]
    seed_dir = Path(argv[3])
    try:
        assert sorted(p.read_bytes() for p in seed_dir.iterdir()) == [
            b"a",
            b"bc",
        ]
    finally:
        shutil.rmtree(seed_dir)


def test_seeded_argv_passes_input_files(tmp_path: Path) -> None:
    """A named input file means a replay run: no seeds are added."""
    crash = tmp_path / "crash-1"
    crash.write_bytes(b"x")
    argv = ["harness.py", "-runs=1", str(crash)]
    assert seeded_argv(argv, [b"seed"]) == argv


def test_require_raises_without_assert() -> None:
    """The oracles fail through an explicit raise."""
    _support.require(True, "unused")
    with pytest.raises(ContractViolationError, match="broken"):
        _support.require(False, "broken")


# Table oracles


def _tables(text: str, tmp_path: Path) -> list[MarkdownTable]:
    path = tmp_path / "doc.md"
    path.write_text(text, encoding="utf-8")
    tables: list[MarkdownTable] = TableParser(path).parse_file()
    return tables


TABLE_TEXT = "intro\n| a | b |\n|:--|--:|\n| 1 | 2 |\nafter\n"


def test_check_parse_rejects_wrong_tables(tmp_path: Path) -> None:
    """Dropped, altered or misclassified rows fail the parse oracle."""
    tables = _tables(TABLE_TEXT, tmp_path)
    fuzz_tables.check_parse(TABLE_TEXT, tables)
    table = tables[0]
    altered = replace(table.rows[0], raw_line="| a | c |")
    flipped = replace(table.rows[2], is_separator=True)
    wrong = [
        [],
        [replace(table, rows=[altered, *table.rows[1:]])],
        [replace(table, rows=[*table.rows[:2], flipped])],
        [replace(table, rows=table.rows[:2], end_line=3)],
        [
            replace(table, rows=table.rows[:1], end_line=2),
            replace(table, rows=table.rows[1:], start_line=3),
        ],
    ]
    for tables_given in wrong:
        with pytest.raises(ContractViolationError):
            fuzz_tables.check_parse(TABLE_TEXT, tables_given)


def test_check_cells_rejects_wrong_splits() -> None:
    """Lost text, split escapes and unsplit pipes fail the cell oracle."""
    fuzz_tables.check_cells(r" a \| b | c ", [r" a \| b ", " c "])
    for inner, cells in (
        (" a | b ", [" a ", " c "]),
        (r" a \| b ", [r" a \\", " b "]),
        (" a | b ", [" a | b "]),
        (" a | b ", [" a ", " b ", ""]),
    ):
        with pytest.raises(ContractViolationError):
            fuzz_tables.check_cells(inner, cells)


def test_check_violations_rejects_wrong_types() -> None:
    """A result that is not a list of violations fails."""
    fuzz_tables.check_violations([])
    for wrong in (None, ("x",), ["x"]):
        with pytest.raises(ContractViolationError):
            fuzz_tables.check_violations(wrong)


def _fixed(fix_text: str, tmp_path: Path) -> MarkdownTable:
    return _tables(fix_text + "\n", tmp_path)[0]


def test_check_fix_rejects_wrong_fixes(tmp_path: Path) -> None:
    """Changed content, rows, alignment or spacing fail the fix oracle."""
    text = "|a|bb|\n|:-|-:|\n|ccc|d|\n"
    table = _tables(text, tmp_path)[0]
    good = "| a   | bb |\n| :-- | -: |\n| ccc | d  |"
    fix = TableFix(
        file_path=table.file_path,
        start_line=1,
        end_line=3,
        original_content=text.rstrip("\n"),
        fixed_content=good,
        violations_fixed=[],
    )
    fuzz_tables.check_fix(table, fix, _fixed(good, tmp_path))
    for wrong in (
        "| a   | bx |\n| :-- | -: |\n| ccc | d  |",
        "| a   | bb |\n| --- | -: |\n| ccc | d  |",
        "| a   | bb |\n| :-- | -- |\n| ccc | d  |",
        "| a  | bb |\n| :-- | -: |\n| ccc | d  |",
        "|a   | bb |\n| :-- | -: |\n| ccc | d  |",
        "| a   | bb |\n| :-- | -: |\n| ccc | d  | e |",
        "| a   | bb |\n| ccc | d  |",
    ):
        wrong_fix = replace(fix, fixed_content=wrong)
        with pytest.raises(ContractViolationError):
            fuzz_tables.check_fix(table, wrong_fix, _fixed(wrong, tmp_path))
    unchanged = replace(fix, fixed_content=fix.original_content)
    with pytest.raises(ContractViolationError):
        fuzz_tables.check_fix(table, unchanged, table)


def test_check_idempotent_rejects_second_fix(tmp_path: Path) -> None:
    """A second fix of fixed content fails the idempotence oracle."""
    fuzz_tables.check_idempotent(None)
    table = _tables(TABLE_TEXT, tmp_path)[0]
    second = TableFix(table.file_path, 2, 4, "x", "y", [])
    with pytest.raises(ContractViolationError):
        fuzz_tables.check_idempotent(second)


def test_check_formatted_rejects_unformatted(tmp_path: Path) -> None:
    """Missing spaces, indented rows or misaligned columns fail."""
    fuzz_tables.check_formatted(
        _tables("| a  |\n| -- |\n| bb |\n", tmp_path)[0], aligned=True
    )
    fuzz_tables.check_formatted(
        _tables("| a |\n| -- |\n", tmp_path)[0], aligned=False
    )
    for text, aligned in (
        ("|a|b|\n|-|-|\n", False),
        ("| a |\n| -- |\n", True),
        ("  | a |\n| b |\n", True),
        ("  | a |\n| b |\n", False),
    ):
        with pytest.raises(ContractViolationError):
            fuzz_tables.check_formatted(
                _tables(text, tmp_path)[0], aligned=aligned
            )


class _NeverFixer:
    """A fixer that never reports a change."""

    def __init__(self, table: MarkdownTable, *_args: object) -> None:
        self.table = table

    def fix(self) -> None:
        return None


def test_skipped_fix_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fixer that declines to fix an unformatted table fails."""
    monkeypatch.setattr(fuzz_tables, "TableFixer", _NeverFixer)
    fuzz_tables.test_one_input(b"| a | b |\n| - | - |\n")
    with pytest.raises(ContractViolationError, match="surrounding spaces"):
        fuzz_tables.test_one_input(b"|a|b|\n|-|-|\n")
    with pytest.raises(ContractViolationError, match="column zero"):
        fuzz_tables.test_one_input(b"  | a |\n| b |\n")


def test_in_place_cell_change_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fixer that rewrites a cell in its input table fails."""

    class _MutatingFixer:
        def __init__(self, table: MarkdownTable, *_args: object) -> None:
            self.table = table

        def fix(self) -> TableFix | None:
            for row in self.table.rows:
                for cell in row.cells:
                    if cell.content.strip() == "a":
                        cell.content = " b "
            fix: TableFix | None = TableFixer(self.table).fix()
            return fix

    monkeypatch.setattr(fuzz_tables, "TableFixer", _MutatingFixer)
    with pytest.raises(ContractViolationError, match="became"):
        fuzz_tables.test_one_input(b"|a|c|\n|-|-|\n")


def test_undecodable_file_must_be_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parsing undecodable bytes without TableParseError fails."""
    monkeypatch.setattr(fuzz_tables, "_parse", lambda _path: [])
    with pytest.raises(ContractViolationError, match="TableParseError"):
        fuzz_tables.test_one_input(b"| \xff |\n")


def test_check_fix_uses_reparsed_rows(tmp_path: Path) -> None:
    """A re-parse that disagrees with the fixed text fails."""
    text = "|a|b|\n|-|-|\n"
    table = _tables(text, tmp_path)[0]
    good = "| a   | b   |\n| --- | --- |"
    fix = TableFix(table.file_path, 1, 2, text.rstrip("\n"), good, [])
    fixed = _fixed(good, tmp_path)
    bad_row = TableRow(
        cells=[TableCell(" z ", 1, 4)],
        line_number=1,
        raw_line="| z |",
    )
    with pytest.raises(ContractViolationError):
        fuzz_tables.check_fix(
            table, fix, replace(fixed, rows=[bad_row, fixed.rows[1]])
        )


# JSONC oracles


def test_jsonc_oracles_reject_wrong_results() -> None:
    """Each JSONC oracle rejects a deliberately wrong answer."""
    fuzz_jsonc.check_unchanged('{"u": "https://x"}', '{"u": "https://x"}')
    with pytest.raises(ContractViolationError):
        fuzz_jsonc.check_unchanged('{"u": "https://x"}', '{"u": "https:')
    fuzz_jsonc.check_planted_comments(["{", "}"], "{ \n} ")
    for wrong in ("{\n}", "{ \n} // c", "{ \n"):
        with pytest.raises(ContractViolationError):
            fuzz_jsonc.check_planted_comments(["{", "}"], wrong)
    fuzz_jsonc.check_idempotent("a ", "a ")
    with pytest.raises(ContractViolationError):
        fuzz_jsonc.check_idempotent("a ", "a")


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({"MD013": {"line_length": 120}}, 120),
        ({"MD013": {"line_length": True}}, None),
        ({"MD013": {"line_length": 1.0}}, None),
        ({"MD013": {"line_length": "80"}}, None),
        ({"MD013": True}, None),
        ([{"MD013": {"line_length": 80}}], None),
    ],
)
def test_expected_line_length(config: object, expected: int | None) -> None:
    """The oracle's own answer is derived from the raw config."""
    assert fuzz_jsonc.expected_line_length(config) == expected


def test_check_line_length_rejects_wrong_results() -> None:
    """A bool, a wrong number or a missing value fails."""
    fuzz_jsonc.check_line_length(80, 80)
    fuzz_jsonc.check_line_length(None, None)
    for expected, wrong in ((None, True), (1, True), (80, 81), (80, None)):
        with pytest.raises(ContractViolationError):
            fuzz_jsonc.check_line_length(expected, wrong)


def test_naive_jsonc_stripping_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The harness catches a stripper that splits on every ``//``."""
    monkeypatch.setattr(
        fuzz_jsonc,
        "_strip_jsonc_line_comments",
        lambda text: "\n".join(
            line.split("//")[0] for line in text.split("\n")
        ),
    )
    with pytest.raises(ContractViolationError):
        fuzz_jsonc.test_one_input(b'{"url": "https://example.com"}')


def test_unescaping_jsonc_stripping_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The harness catches a stripper that rewrites ``\\/`` as ``/``.

    Only a JSON input spelled with ``\\/`` reaches it: ``json.dumps``
    never writes that escape, and escapes the backslash before it.
    """
    monkeypatch.setattr(
        fuzz_jsonc,
        "_strip_jsonc_line_comments",
        lambda text: re.sub(
            r"(?<!\\)\\/", "/", _strip_jsonc_line_comments(text)
        ),
    )
    with pytest.raises(ContractViolationError):
        fuzz_jsonc.test_one_input(b'{"url": "https:\\/\\/example.com"}')


# Name oracles


def test_check_temp_path_rejects_wrong_paths(tmp_path: Path) -> None:
    """Escaping, misnamed, missing or wrongly refused paths fail."""
    temp_dir = Path(tempfile.gettempdir())
    with tempfile.NamedTemporaryFile(
        prefix="mdtf_", suffix="_a_b.md", delete=False
    ) as handle:
        good = Path(handle.name)
    try:
        fuzz_names.check_temp_path("a/b.md", good)
        for name, wrong in (
            ("a/b.md", tmp_path / good.name),
            ("a/b.md", temp_dir / ".." / good.name),
            ("a/c.md", good),
            ("a/b.md", temp_dir / "mdtf__a_b.md"),
            ("a/b.md", temp_dir / "x_a_b.md"),
        ):
            with pytest.raises(ContractViolationError):
                fuzz_names.check_temp_path(name, wrong)
    finally:
        good.unlink()
    with pytest.raises(ContractViolationError):
        fuzz_names.check_temp_path("a/b.md", good)
    fuzz_names.check_temp_path("x" * 300, OSError(36, "too long"))
    with pytest.raises(ContractViolationError):
        fuzz_names.check_temp_path("//a", FileNotFoundError(2, "missing"))


def test_expected_suffix_drops_traversal() -> None:
    """The oracle's suffix keeps only the name's real components."""
    assert fuzz_names.expected_suffix("../../etc/passwd") == "_etc_passwd"
    assert fuzz_names.expected_suffix("//a/./b") == "_a_b"
    assert fuzz_names.expected_suffix("..") == "_markdown_table_fixer.tmp"


def test_check_org_rejects_wrong_results() -> None:
    """Changed plain values, GitHub URLs kept whole and refusals fail."""
    fuzz_names.check_org(" myorg/ ", "myorg")
    fuzz_names.check_org("https://github.com/a/b", "a")
    fuzz_names.check_org("https://github.com/a/b?x=1", "a")
    fuzz_names.check_org("https://github.com//a/b#x", "a")
    fuzz_names.check_org("https://github.com/acme;extra/repo", "acme;extra")
    fuzz_names.check_org("https://github.com/acme;x", "acme")
    fuzz_names.check_org("git+ssh://github.com/acme;x", "acme;x")
    for refused in ("https://github.com", "github.com/;x", "https://[x/a"):
        fuzz_names.check_org(refused, ValueError("refused"))
    for org, wrong in (
        (" myorg/ ", "myorg/"),
        ("myorg", ValueError("refused")),
        ("https://evil.example/a", ValueError("refused")),
        ("https://github.com/a", ValueError("refused")),
        (
            "https://github.com/acme/repo?x=1",
            "https://github.com/acme/repo?x=1",
        ),
        ("https://evil.example/a", "a"),
        ("https://evil.example/github.com/victim", "victim"),
        ("evil.example/github.com/victim", "victim"),
        ("https://github.com/a/b", "a/b"),
        ("https://github.com/a/b", ""),
        ("https://github.com/a/b", "c"),
        ("https://github.com/ab/c", "a"),
        ("https://github.com/acme;extra/repo", "acme"),
        ("https://github.com/acme/repo?x=1", "repo"),
        ("https://github.com//acme/repo#x", "repo"),
        ("git+ssh://github.com/acme;x", "acme"),
    ):
        with pytest.raises(ContractViolationError):
            fuzz_names.check_org(org, wrong)


def test_check_org_exact_rejects_wrong_results() -> None:
    """A lookalike host taken as GitHub, or a missed refusal, fails."""
    fuzz_names.check_org_exact("github.com", None, ValueError("no org"))
    fuzz_names.check_org_exact("github.com/a", "a", "a")
    with pytest.raises(ContractViolationError):
        fuzz_names.check_org_exact("github.com", None, "github.com")
    with pytest.raises(ContractViolationError):
        fuzz_names.check_org_exact("myorg", "myorg", ValueError("refused"))
    with pytest.raises(ContractViolationError):
        fuzz_names.check_org_exact(
            "evil-github.com.example/a", "evil-github.com.example/a", "a"
        )


def test_built_org_values_cover_lookalikes() -> None:
    """Built values include bare names, queries, refusals and lookalikes."""
    cases = dict(fuzz_names.built_org_values("org"))
    assert cases["myorg"] == "myorg"
    assert cases[" org/ "] == "org"
    assert cases["https://github.com"] is None
    assert cases["https://github.com/org/repo"] == "org"
    assert cases["https://github.com/org?q=1#f"] == "org"
    assert cases["https://github.com/org/repo?q=1"] == "org"
    assert cases["https://github.com/org;p"] == "org"
    assert cases["https://github.com/org;p/repo"] == "org;p"
    host_cases = fuzz_names.built_org_values("github.com")
    assert ("github.com", "github.com") not in host_cases
    assert (
        cases["https://evil-github.com.example/org"]
        == "https://evil-github.com.example/org"
    )
