"""Tests for ``jacked tests report`` on the coverage world (``tests/_testdiet_coverage.py``).

The flow tests: the final gate against the chain, the coverage block on the final tree, the place of a candidate
ledger, and the privacy check. The sections of the report are rule tests on data in ``test_testdiet_report.py``.
"""

from __future__ import annotations

import json

import pytest

from jacked.testdiet import privacy, tree
from tests._testdiet import make_case, store_run
from tests._testdiet_coverage import DIVIDE, GATE, commit_all, coverage_world, final_gate, write_ledger
from tests.unit.test_testdiet_collect import invoke
from tests.unit.test_testdiet_ledger import FAKE_MACHINE, make_row
from tests.unit.test_testdiet_report import _section


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)
    return coverage_world(tmp_path, monkeypatch)


def _report(world, out, *after: str):
    return invoke("report", "--ledger", str(world.ledger_path), *(("--after", after[0]) if after else ()), "-o", str(out))


def test_report_accepts_an_after_run_that_differs_from_the_last_after_only_in_the_run_folder(world, tmp_path):
    run = final_gate(world)
    out = tmp_path / "report.html"
    result = _report(world, out, run)
    assert result.exit_code == 0, result.stderr
    assert result.stdout.splitlines() == [str(out)]
    page = out.read_text(encoding="utf-8")
    assert run in _section(page, "facts") and "tests/test_divide.py::test_divide" in _section(page, "loss")
    numbers = _section(page, "numbers")
    assert "noise not measured" in numbers and "ledger.json" not in numbers  # ruling 29


def test_report_refuses_an_after_run_of_a_different_tree(world, tmp_path):
    run = store_run(world.store, "20261128T100000", exit_code=0, tree=world.base_tree, commit=world.base_commit,
                    command_sha=GATE, tests=[make_case("tests/test_calc.py::test_add", "tests/test_calc.py", 1.0)])
    out = tmp_path / "report.html"
    result = _report(world, out, run)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [f"jacked tests: the tree of the run {run} is not the after tree of batch 1 "
                                          f"outside the run files: 1 path, such as {DIVIDE}"]
    assert not out.exists()


def _block(world, before: str, after: str) -> None:
    value = json.loads(world.ledger_path.read_bytes())
    value["coverage"] = {"before": {"xml_sha256": "ab" * 32, "tree": before},
                         "after": {"xml_sha256": "cd" * 32, "tree": after},
                         "lost": [{"file": "src/calc.py", "lines": [13, 14, 15, 16]}], "not_compared": []}
    write_ledger(world.top, value)
    commit_all(world.top, "the coverage block")


@pytest.mark.parametrize("side, name", [("before", "base_tree"), ("after", "the after tree of batch 1")])
def test_report_refuses_a_coverage_block_of_another_tree(world, tmp_path, side, name):
    # Ruling 44: the coverage block holds only after the last batch, so the report checks it on the final tree.
    _block(world, world.after_tree if side == "before" else world.base_tree,
           world.base_tree if side == "after" else world.after_tree)
    result = _report(world, tmp_path / "report.html")
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [f"jacked tests: the coverage block is not the coverage of the final tree: "
                                          f"its {side} tree is not {name} outside the run files. Run jacked tests "
                                          "covdiff again."]


def test_report_shows_a_coverage_block_of_the_chain(world, tmp_path):
    _block(world, world.base_tree, world.after_tree)
    out = tmp_path / "report.html"
    result = _report(world, out)
    assert result.exit_code == 0, result.stderr
    coverage = _section(out.read_text(encoding="utf-8"), "coverage")
    assert "13-16" in coverage and "coverage not run" not in coverage


def test_the_report_of_a_candidate_ledger_in_the_git_folder_has_no_final_gate(world, tmp_path):
    folder = tree.common_dir(world.top) / "jacked-test-diet" / "2026-11-28-report"
    folder.mkdir(parents=True)
    value = json.loads(world.ledger_path.read_bytes())
    value.update(batches={}, rows=[make_row("R001", "tests/test_divide.py::test_divide", keeper="tests/test_calc.py"
                                                                                                "::test_add")])
    (folder / "ledger.json").write_text(json.dumps(value), encoding="ascii")
    out = folder / "report.html"
    result = invoke("report", "--ledger", str(folder / "ledger.json"), "-o", str(out))
    assert result.exit_code == 0, result.stderr
    page = out.read_text(encoding="utf-8")
    assert "no final gate: this report compares no times" in page and "R001" in _section(page, "unproved")


def test_the_report_refuses_a_baseline_run_that_proves_no_tree(world, tmp_path):
    # Found by a walk of /test-diet report: a gate that wrote bytecode into the work tree gave a run whose run line
    # said "verdict passed", and the report showed it as the baseline with no warning.
    run = store_run(world.store, "20261128T090000", exit_code=0, tree=world.base_tree, commit=world.base_commit,
                    command_sha=GATE, tree_changed=True,
                    tests=[make_case("tests/test_calc.py::test_add", "tests/test_calc.py", 1.0)])
    folder = tree.common_dir(world.top) / "jacked-test-diet" / "2026-11-28-report"
    folder.mkdir(parents=True)
    value = json.loads(world.ledger_path.read_bytes())
    value.update(batches={}, baseline_run=run, rows=[])
    (folder / "ledger.json").write_text(json.dumps(value), encoding="ascii")
    out = folder / "report.html"
    result = invoke("report", "--ledger", str(folder / "ledger.json"), "-o", str(out))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [f"jacked tests: the baseline run {run} proves no tree: the gate changed "
                                          "the tree. Remove the cause, run the gate again, and name the run that "
                                          "jacked tests seen returns."]
    assert not out.exists()


def test_the_report_is_refused_when_a_field_holds_the_home_path(world, tmp_path):
    value = json.loads(world.ledger_path.read_bytes())
    value["rows"][0]["detects"] = f"see {FAKE_MACHINE.home}/notes.txt"
    write_ledger(world.top, value)
    commit_all(world.top, "a private value")
    out = tmp_path / "report.html"
    result = _report(world, out)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["jacked tests: R001: the field detects holds a private value of this machine"]
    assert not out.exists()


@pytest.mark.parametrize("target", ["ledger", "evidence", "proof", "readme"])
def test_report_refuses_an_out_that_is_a_run_file_or_a_file_that_is_not_a_report(world, target):
    # One slip in the command line must not replace the tracked evidence with the page.
    folder = world.ledger_path.parent
    out = {"ledger": world.ledger_path, "evidence": folder / "baseline.json", "proof": folder / "proofs" / "R001.patch",
           "readme": world.top / "README.md"}[target]
    kept = out.read_bytes() if out.exists() else None
    result = _report(world, out)
    assert result.exit_code == 1 and len(result.stderr.splitlines()) == 1, result.stderr
    assert (out.read_bytes() if out.exists() else None) == kept


def test_report_writes_over_a_report_that_it_wrote(world, tmp_path):
    out = world.ledger_path.parent / "report.html"
    assert _report(world, out).exit_code == 0
    result = _report(world, out)
    assert result.exit_code == 0, result.stderr
