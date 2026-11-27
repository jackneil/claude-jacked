"""One reparse-point check in jacked: ``jacked.regular_file.is_reparse_point``.

A Windows directory junction is the folder link that Windows makes with no
privilege, and ``stat.S_ISLNK`` does not see it. Each module that refuses a
link calls the one helper, so a fix of the check reaches each caller.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import jacked
from jacked.regular_file import FILE_ATTRIBUTE_REPARSE_POINT, is_reparse_point

PACKAGE = Path(jacked.__file__).resolve().parent
HOME = PACKAGE / "regular_file.py"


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
        if "st_file_attributes" in text or re.search(r"\b0x400\b", text):
            offenders.append(path.relative_to(PACKAGE).as_posix())
    assert offenders == [], "call jacked.regular_file.is_reparse_point instead"
