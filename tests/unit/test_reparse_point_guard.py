"""One reparse-point check in jacked: ``jacked.regular_file.is_reparse_point``.

A Windows directory junction is the folder link that Windows makes with no
privilege, and ``stat.S_ISLNK`` does not see it. Each module that refuses a
link calls the one helper, so a fix of the check reaches each caller.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import jacked
from jacked.regular_file import FILE_ATTRIBUTE_REPARSE_POINT, is_reparse_point

PACKAGE = Path(jacked.__file__).resolve().parent
HOME = PACKAGE / "regular_file.py"
#: A copy of the check: the attribute, the bit, the junction-only calls (not on Python 3.11) and the stat name.
COPY_RE = re.compile(r"st_file_attributes|\b0x400\b|\bis_?junction\b|\bstat\.FILE_ATTRIBUTE_REPARSE_POINT\b")


def test_is_reparse_point_reads_the_reparse_point_bit():
    assert is_reparse_point(SimpleNamespace(st_file_attributes=FILE_ATTRIBUTE_REPARSE_POINT | 0x10))
    assert not is_reparse_point(SimpleNamespace(st_file_attributes=0x10))
    assert not is_reparse_point(SimpleNamespace())


def test_no_module_outside_regular_file_reads_the_reparse_point_bit():
    offenders = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if path == HOME:
            continue
        text = path.read_bytes().decode("utf-8")
        if COPY_RE.search(text):
            offenders.append(path.relative_to(PACKAGE).as_posix())
    assert offenders == [], "call jacked.regular_file.is_reparse_point instead"


@pytest.mark.parametrize("text, copy", [
    ("info.st_file_attributes & 1024", True),
    ("attributes & 0x400", True),
    ("os.path.isjunction(path)", True),
    ("Path(path).is_junction()", True),
    ("attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT", True),
    ("from jacked.regular_file import FILE_ATTRIBUTE_REPARSE_POINT as _FILE_ATTRIBUTE_REPARSE_POINT", False),
    ("is_reparse_point(info)", False),
    ("GENERIC_WRITE = 0x40000000", False),
])
def test_the_guard_finds_each_form_of_a_copy(text, copy):
    assert bool(COPY_RE.search(text)) is copy
