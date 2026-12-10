"""The show-me and reimagine skill folders ship in the public package: no home path, email address or tailnet host in them.

Both skills were ported from private scratch scripts that carried a user's paths and project prompts; nothing else
scans these folders, so a leftover would ship on the next release.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[3] / "jacked" / "data" / "skills"
FOLDERS = ("show-me", "reimagine")

#: A home folder of Windows, macOS or Linux; an email address; a tailnet host name.
PATTERNS = {
    "home path": re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>]+|/Users/[^/\s\"'<>]+|/home/[^/\s\"'<>]+"),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}"),
    "tailnet host": re.compile(r"\.ts\.net\b"),
}

#: Matches that are placeholders, not a person's data.
ALLOWED = re.compile(r"/Users/<|/home/<|@example\.(com|org)")


def _files() -> list[Path]:
    return [p for name in FOLDERS for p in sorted((SKILLS / name).rglob("*")) if p.is_file()]


def test_both_folders_ship_files():
    assert {p.relative_to(SKILLS).parts[0] for p in _files()} == set(FOLDERS)


@pytest.mark.parametrize("path", _files(), ids=lambda p: p.relative_to(SKILLS).as_posix())
def test_no_private_data(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    hits = [
        f"{kind}: {m.group(0)}"
        for kind, rx in PATTERNS.items()
        for m in rx.finditer(text)
        if not ALLOWED.search(text[m.start(): m.end() + 2])
    ]
    assert not hits, hits
