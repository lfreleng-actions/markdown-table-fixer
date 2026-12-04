# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Tests for the temp file path built from a repository file name."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

import pytest

from markdown_table_fixer.pr_fixer import _sanitized_temp_path

# Windows reads a leading "//" as a UNC server and share, not a root.
POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix", reason="POSIX meaning of a leading //"
)


@pytest.mark.parametrize(
    ("filename", "suffix"),
    [
        ("docs/a.md", "_docs_a.md"),
        ("../../etc/passwd", "_etc_passwd"),
        ("/abs/a.md", "_abs_a.md"),
        pytest.param("///abs/a.md", "_abs_a.md", marks=POSIX_ONLY),
        pytest.param(
            "//abs/a.md",
            "_abs_a.md",
            marks=[
                POSIX_ONLY,
                pytest.mark.xfail(strict=True, raises=FileNotFoundError),
            ],
        ),
        pytest.param(
            "//",
            "_markdown_table_fixer.tmp",
            marks=pytest.mark.xfail(strict=True, raises=OSError),
        ),
    ],
)
def test_temp_path_stays_in_temp_dir(filename: str, suffix: str) -> None:
    """The file is made directly in the temp dir, named after the parts."""
    path = _sanitized_temp_path(filename)
    try:
        assert path.parent == Path(tempfile.gettempdir())
        assert path.name.startswith("mdtf_")
        assert path.name.endswith(suffix)
        assert path.is_file()
    finally:
        path.unlink()
