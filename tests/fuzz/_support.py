# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Helpers shared by the fuzz harnesses.

Nothing here loads the fuzzing engine: each harness does that itself,
inside its own ``main``, so the harness modules import anywhere.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


class ContractViolationError(AssertionError):
    """An input made the code under test break its documented contract."""


def require(condition: bool, message: str) -> None:
    """Raise :class:`ContractViolationError` unless ``condition`` holds.

    An explicit raise rather than ``assert`` keeps the oracles live
    under ``python -O``.
    """
    if not condition:
        raise ContractViolationError(message)


def seeded_argv(argv: Sequence[str], seeds: Sequence[bytes]) -> list[str]:
    """Return the engine arguments, with a seed corpus appended.

    When an argument names an existing file, the engine runs each named
    input once and the arguments pass through unchanged. Otherwise the
    seeds are written to a fresh temporary directory, which goes after
    any corpus directories given, so the engine keeps new inputs in the
    first directory named.
    """
    args = list(argv)
    if any(Path(arg).is_file() for arg in args[1:] if not arg.startswith("-")):
        return args
    seed_dir = Path(tempfile.mkdtemp(prefix="mdtf_fuzz_seeds_"))
    for index, seed in enumerate(seeds):
        (seed_dir / f"seed_{index:03d}").write_bytes(seed)
    args.append(str(seed_dir))
    return args
