# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: repository-controlled file names and organisation names.

Run from the repository root::

    python tests/fuzz/fuzz_names.py [libFuzzer options] [corpus dir ...]

The input is a name, decoded from UTF-8 as POSIX decodes file names
and arguments (``surrogateescape``). The contract checked, in the
code's own words:

* ``pr_fixer._sanitized_temp_path`` -- "only its path components
  (minus any ``..``/separators) form a readable suffix; the file
  itself is created via ``tempfile.NamedTemporaryFile``, giving it an
  unpredictable name under the system temp directory. This prevents
  path traversal (a crafted ``../../etc/passwd`` cannot escape the temp
  dir)". On POSIX, for any name without NUL (which git forbids), the
  file is created directly in ``tempfile.gettempdir()``, its name
  starts ``mdtf_`` and ends ``_`` plus the name's components joined
  with ``_``. A name whose file name would exceed the 255-byte limit
  may raise ``OSError`` instead; that fails closed, and both callers
  contain it. No other exception is allowed. Windows reads a leading
  ``//`` or a drive letter as part of the anchor, so the check runs
  on POSIX alone.
* ``cli._normalize_org_name`` -- "A GitHub URL prefix is only stripped
  when the parsed hostname is exactly ``github.com`` (or
  ``www.github.com``)" and "Raises: ValueError: If a GitHub host is
  supplied without an organization segment". It raises nothing but
  ``ValueError``, and that only for a GitHub URL whose path holds no
  segment or for a value ``urlsplit`` cannot parse. A value whose
  parsed hostname is not GitHub's, a bare name included, comes back as
  given, less surrounding whitespace and slashes, even when
  ``github.com`` sits in its path. A GitHub URL gives a whole segment
  of its path, never empty, never holding ``/`` and never the URL
  itself: the first non-empty segment, the organisation, whatever
  follows it. Parameters (``;...``) leave only the last segment, and
  only for a scheme that takes them. Values built around the input
  check exact answers and refusals: bare names, URLs with a query, fragment
  or parameters, and lookalike hosts such as
  ``evil-github.com.example``.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit, uses_params

if __name__ == "__main__":
    _ROOT = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(_ROOT / "src"), str(_ROOT)]

from markdown_table_fixer.cli import _normalize_org_name  # noqa: E402
from markdown_table_fixer.pr_fixer import _sanitized_temp_path  # noqa: E402
from tests.fuzz._support import require, seeded_argv  # noqa: E402

_NAME_MAX = 255
_PREFIX = "mdtf_"
# tempfile's random part; only its length matters, to size the name.
_RANDOM_PART = "x" * 8
_GITHUB_HOSTS = ("github.com", "www.github.com")
_OTHER_HOSTS = (
    "evil-github.com.example",
    "github.com.example",
    "notgithub.com",
    "api.github.com",
    "github.co",
    "github.com.",
)
_SCHEMES = ("", "//", "https://", "http://", "HTTPS://", "ftp://")
_BARE_ORGS = ("myorg", "lfreleng-actions", "My.Org_1", "github", "a")
_ORG_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_."
)


def expected_suffix(filename: str) -> str:
    """Return ``_`` and the name's components, derived from the raw name."""
    separators = [sep for sep in (os.sep, os.altsep) if sep]
    components = [filename]
    for separator in separators:
        components = [
            piece for part in components for piece in part.split(separator)
        ]
    kept = [part for part in components if part not in ("", ".", "..", "\\")]
    return "_" + ("_".join(kept) or "markdown_table_fixer.tmp")


def check_temp_path(filename: str, outcome: Path | OSError) -> None:
    """Check one ``_sanitized_temp_path`` result against its input."""
    suffix = expected_suffix(filename)
    if isinstance(outcome, OSError):
        size = len(os.fsencode(_PREFIX + _RANDOM_PART + suffix))
        require(
            size > _NAME_MAX,
            f"{filename!r} raised {outcome!r} for a {size}-byte name",
        )
        return
    require(
        outcome.parent == Path(tempfile.gettempdir()),
        f"{filename!r} gave {outcome} outside the temp dir",
    )
    require(
        outcome.name.startswith(_PREFIX) and outcome.name.endswith(suffix),
        f"{filename!r} gave name {outcome.name!r}",
    )
    require(
        len(outcome.name) > len(_PREFIX) + len(suffix),
        f"{filename!r} gave {outcome.name!r} with no random part",
    )
    require(outcome.is_file(), f"{filename!r} gave {outcome}, not a file")


def check_org(org: str, outcome: str | ValueError) -> None:
    """Check ``_normalize_org_name`` on an arbitrary value."""
    candidate = org.strip()
    parsed = _parses(candidate)
    segments = _github_segments(candidate) if parsed else None
    first = next((part for part in segments or [] if part), None)
    if isinstance(outcome, ValueError):
        require(
            not parsed or (segments is not None and first is None),
            f"{org!r} refused: {outcome!r}",
        )
        return
    if segments is None:
        require(outcome == candidate.strip("/"), f"{org!r} gave {outcome!r}")
        return
    require(
        first is not None and outcome == first,
        f"GitHub value {org!r} gave {outcome!r}, not {first!r}",
    )


def _split_target(value: str) -> str:
    """Return ``value`` as a URL; without ``://`` or ``//`` it is a host."""
    has_authority = "://" in value or value.startswith("//")
    return value if has_authority else f"//{value}"


def _parses(value: str) -> bool:
    """Return True when ``urlsplit`` accepts ``value`` and its hostname."""
    try:
        _ = urlsplit(_split_target(value)).hostname
    except ValueError:
        return False
    return True


def _github_segments(value: str) -> list[str] | None:
    """Return the URL path's segments when ``value`` names a GitHub host.

    Returns None for any other hostname, and for a value ``urlsplit``
    cannot parse. For a scheme that takes parameters (``uses_params``),
    URL parsing splits ``;...`` off the last segment and no other, so
    only the last segment loses them.
    """
    try:
        parts = urlsplit(_split_target(value))
        hostname = parts.hostname
    except ValueError:
        return None
    if (hostname or "").lower() not in _GITHUB_HOSTS:
        return None
    segments = parts.path.split("/")
    if parts.scheme in uses_params:
        segments[-1] = segments[-1].split(";", 1)[0]
    return segments


def check_org_exact(
    org: str, expected: str | None, outcome: str | ValueError
) -> None:
    """Check a built value gave exactly ``expected``; None means refusal."""
    if expected is None:
        require(
            isinstance(outcome, ValueError), f"{org!r} not refused: {outcome!r}"
        )
        return
    require(outcome == expected, f"{org!r} gave {outcome!r}, not {expected!r}")


def built_org_values(text: str) -> list[tuple[str, str | None]]:
    """Return values built from ``text`` with the answer each must give."""
    segment = "".join(char for char in text if char in _ORG_CHARS)
    cases: list[tuple[str, str | None]] = []
    bare: list[str] = list(_BARE_ORGS)
    if segment and segment.lower() not in _GITHUB_HOSTS:
        bare.append(segment)
    for name in bare:
        cases.append((name, name))
        cases.append((f" {name}/ ", name))
    for scheme in _SCHEMES:
        for host in _GITHUB_HOSTS + tuple(h.upper() for h in _GITHUB_HOSTS):
            for authority in (host, f"user@{host}", f"{host}:443"):
                base = f"{scheme}{authority}"
                cases.append((f" {base}/{segment}/ ", segment or None))
                cases.append((f"{base}/{segment}/repo", segment or "repo"))
                cases.append((f"{base}/{segment}?q=1#f", segment or None))
                cases.append((f"{base}/{segment}/repo?q=1", segment or "repo"))
                cases.append((f"{base}/{segment};p", segment or None))
                cases.append((f"{base}/{segment};p/repo", f"{segment};p"))
                cases.append((base, None))
        for host in _OTHER_HOSTS:
            value = f"{scheme}{host}/{segment}"
            cases.append((value, value.strip("/")))
    return cases


def _temp_path(filename: str) -> Path | OSError:
    """Run ``_sanitized_temp_path``, returning an ``OSError`` it raises."""
    try:
        path: Path = _sanitized_temp_path(filename)
    except OSError as error:
        return error
    return path


def _org(org: str) -> str | ValueError:
    """Run ``_normalize_org_name``, returning the ``ValueError`` it raises."""
    try:
        name: str = _normalize_org_name(org)
    except ValueError as error:
        return error
    return name


def test_one_input(data: bytes) -> None:
    """Run every name check on one input."""
    text = data.decode("utf-8", "surrogateescape")

    if os.name == "posix":
        filename = text.replace("\x00", "")
        outcome = _temp_path(filename)
        try:
            check_temp_path(filename, outcome)
        finally:
            if isinstance(outcome, Path):
                outcome.unlink(missing_ok=True)

    check_org(text, _org(text))
    for org, expected in built_org_values(text):
        check_org_exact(org, expected, _org(org))


SEEDS: list[bytes] = [
    b"docs/README.md",
    b"../../etc/passwd",
    b"..\\..\\windows\\win.ini",
    b"/abs/path/file.md",
    b"//double/leading.md",
    b"a//b/./c/../d.md",
    b".",
    b"..",
    b"",
    b"\\",
    b"spaces in name/\xe5\x90\x8d\xe5\x89\x8d.md",
    b"invalid\xff\xfeutf8.md",
    b"nul\x00inside.md",
    b"y" * 241,
    b"y" * 242,
    b"dir/" + b"x" * 240 + b".md",
    b"/".join([b"d" * 100] * 3) + b".md",
    b"myorg",
    b"https://github.com/myorg",
    b"https://www.github.com/myorg/repo",
    b"https://github.com/acme/repo?x=1",
    b"https://github.com//acme/repo#x",
    b"https://github.com/;x",
    b"https://github.com/acme;extra/repo",
    b"git+ssh://github.com/acme;x",
    b"  github.com/myorg/  ",
    b"https://github.com",
    b"https://github.com/",
    b"https://evil-github.com.example/myorg",
    b"https://evil.example/github.com/victim",
    b"https://github.com.evil/myorg",
    b"https://git\thub.com/myorg",
    b"https://[github.com/myorg",
    b"http://user:pw@GitHub.com:8080/org",
    b"github.com\xef\xbc\x8fmyorg",
]


def main() -> None:
    """Fuzz the name checks (see the module docstring)."""
    import atheris  # type: ignore[import-not-found,import-untyped]

    atheris.instrument_all()
    atheris.Setup(seeded_argv(sys.argv, SEEDS), test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
