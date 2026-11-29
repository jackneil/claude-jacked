"""The rootdir check of a pytest listing on the files of each shape in memory: no git, no store and no process.

Each shape of ``REFUSED`` and ``STORED`` (test_testdiet_rootdir.py) has a capture of its real pytest listing. The
listing goes through the parser of collect (``listing.ids_from_listing``), and ``pytest_rootdir.listing_line`` reads
the files of the shape (with the README.md of ``make_repo``). The flow of collect, run and ids on real trees is in
test_testdiet_rootdir.py.
"""

from __future__ import annotations

import pytest

from jacked.testdiet import listing, pytest_rootdir
from tests._testdiet_rules import DATA_TOP, no_processes
from tests.unit.test_testdiet_rootdir import REFUSED, STORED, _captured


@pytest.fixture(autouse=True)
def _no_processes(monkeypatch):
    no_processes(monkeypatch)


def _listing_line(name: str) -> str | None:
    """The rootdir line of the captured listing ``name`` of ``REFUSED`` or ``STORED``, on its files in memory."""
    folder, files, _, *_ = {**REFUSED, **STORED}[name]
    text, _ = _captured(f"collect-{name}")
    found = listing.ids_from_listing("pytest", text.decode("utf-8"), root=DATA_TOP)
    return pytest_rootdir.listing_line({"README.md": b"sample\n", **files}, folder, pytest_rootdir.id_files(found),
                                       str(DATA_TOP))


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_the_rootdir_check_refuses_a_listing_that_pytest_named_from_another_rootdir(name):
    assert _listing_line(name) == REFUSED[name][3]


@pytest.mark.parametrize("name", sorted(STORED))
def test_the_rootdir_check_accepts_a_listing_that_one_rootdir_names(name):
    assert _listing_line(name) is None
