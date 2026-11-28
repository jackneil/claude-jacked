"""Tests for ``jacked tests ledger digest PATH``: the row_digest of each row, from the file of the work tree.

The command reads a file and runs no git, so each test is a flow on a ledger file in a temporary folder.
"""

from __future__ import annotations

import json

from jacked.testdiet.ledger_model import row_digest
from tests._testdiet_rules import no_processes
from tests.unit.test_testdiet_collect import invoke
from tests.unit.test_testdiet_ledger import make_row


def test_ledger_digest_prints_the_digest_of_each_row_of_the_file(tmp_path, monkeypatch):
    no_processes(monkeypatch)
    rows = [make_row("R001", "tests/test_a.py::test_one", keeper="tests/test_b.py::test_two"),
            make_row("R002", "tests/test_a.py::test_three", mark="speed", kind=None)]
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps({"version": 1, "rows": rows}), encoding="ascii")
    result = invoke("ledger", "digest", str(path))
    assert result.exit_code == 0, result.stderr
    assert result.stdout.splitlines() == [f"R001 {row_digest(rows[0])}", f"R002 {row_digest(rows[1])}"]
    assert path.read_text(encoding="ascii") == json.dumps({"version": 1, "rows": rows})


def test_ledger_digest_refuses_a_file_that_is_not_a_ledger_with_one_line(tmp_path, monkeypatch):
    no_processes(monkeypatch)
    path = tmp_path / "ledger.json"
    for text in ("not json", '{"version": 1}'):
        path.write_text(text, encoding="ascii")
        result = invoke("ledger", "digest", str(path))
        assert result.exit_code == 1 and len(result.stderr.splitlines()) == 1, result.stderr
