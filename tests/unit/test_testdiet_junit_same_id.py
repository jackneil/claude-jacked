"""Tests moved from test_testdiet_junit.py, as they were: same-ID elements, by runner."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from jacked.testdiet.junit import read_junit
from tests._testdiet import REPORT_ROOT, fixture_project, fixture_reports, provenance

from tests.unit.test_testdiet_junit import (  # noqa: F401 -- fixtures by name, autouse fixtures too
    _write,
)

# --------------------------------------------------------------------------- same-ID elements, by runner


def test_the_go_rerun_capture_stays_flaky_and_its_gate_stays_passed():
    """A control of b-L3: it passes on the code before the per-runner rule by design.

    The rule changed the other runners; this pins that the real go capture keeps its result.
    """
    from jacked.testdiet import history

    data = read_junit(fixture_reports("go_rerun"), root=fixture_project("go_rerun"), report_root=REPORT_ROOT)
    assert {c.id: c.state for c in data.tests}["example.com/sample/calc.TestFailsThenPasses"] == "flaky"
    assert history.verdict_of(0, data) == "passed"


@pytest.mark.parametrize("children, state", [
    (("", "<failure/>"), "failed"),           # passed, then failed: the last attempt decides
    (("<failure/>", "<failure/>"), "failed"),
    (("<failure/>", ""), "flaky"),             # failed, then passed
    (("<failure/>", "<error/>"), "error"),
])
def test_a_go_report_gives_each_id_the_state_of_its_last_attempt(tmp_path, children, state):
    cases = "".join(f'<testcase classname="example.com/x" name="TestA">{c}</testcase>' for c in children)
    report = _write(tmp_path, f'<testsuites><testsuite name="example.com/x">{cases}</testsuite></testsuites>')
    (case,) = read_junit([report], root=tmp_path, runner="go").tests
    assert (case.state, case.attempts) == (state, 2)


@pytest.mark.parametrize("runner", ["jest", "vitest", "pytest", "playwright", "nextest"])
def test_two_tests_with_one_id_in_one_report_are_failing_when_one_failed(tmp_path, runner):
    from jacked.testdiet import history

    report = _write(tmp_path, (
        '<testsuites name="jest tests"><testsuite name="a.test.js">'
        '<testcase classname="works" name="works" file="a.test.js"/>'
        '<testcase classname="works" name="works" file="a.test.js"><failure type="E"/></testcase>'
        "</testsuite></testsuites>"))
    (case,) = read_junit([report], root=tmp_path, runner=runner).tests
    assert (case.state, case.failure_type) == ("failed", "E")
    data = read_junit([report], root=tmp_path, runner=runner)
    assert history.verdict_of(0, data) == "conflict" and history.failing_of(data) == (case.id,)


def test_a_suite_count_with_non_ascii_digits_counts_zero(tmp_path):
    report = _write(tmp_path, '<testsuites failures="١"><testsuite name="s" failures="١">'
                              '<testcase classname="a" name="t"/></testsuite></testsuites>')
    assert read_junit([report], root=tmp_path).suite_failures == 0


def test_capture_imports_no_private_name_of_capture_tools():
    # R4-6: capture.py imported _run from capture_tools; a name that another module uses is public.
    import ast

    path = Path(__file__).resolve().parents[1] / "fixtures" / "testdiet" / "capture.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = [alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
             and (node.module or "").endswith("capture_tools") for alias in node.names]
    assert names and not [name for name in names if name.startswith("_")], names


def _capture_module(monkeypatch):
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "fixtures" / "testdiet" / "capture.py"
    spec = importlib.util.spec_from_file_location("testdiet_capture", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)  # dataclasses read the module of a class
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("failure", ["private", "tools"])
def test_a_partial_capture_that_fails_a_check_changes_no_file(tmp_path, monkeypatch, failure):
    # R2-17: with --only, the stale reports of the runs were deleted before the privacy check.
    capture = _capture_module(monkeypatch)
    reports, provenance_file = tmp_path / "reports", tmp_path / "PROVENANCE.json"
    shutil.copytree(capture.REPORTS, reports)
    shutil.copy(capture.PROVENANCE, provenance_file)
    monkeypatch.setattr(capture, "REPORTS", reports)
    monkeypatch.setattr(capture, "PROVENANCE", provenance_file)
    before = {path.name: path.read_bytes() for path in reports.iterdir()}
    old = provenance()
    tools = old["tools"] if failure == "private" else {**old["tools"], "uv": "uv 0.0.0"}
    home = "/Users/sample-private-home"
    run = {"name": "pytest", "project": "projects/pytest", "files": ["pytest.xml"],
           "commands": [{"kind": "run", "argv": [f"{home}/bin/python"], "env": {}, "exit_code": 0}]}
    captured = capture.Captured(tools=tools, runs=[run], written={"pytest.xml": b"<testsuites/>"})
    with pytest.raises(capture.CaptureError):
        capture._write_partial({"pytest"}, captured, {"host": "sample-host", "login": "sample-login", "home": home})
    assert {path.name: path.read_bytes() for path in reports.iterdir()} == before
    assert json.loads(provenance_file.read_bytes()) == old


@pytest.mark.parametrize("project", ["vitest_duplicate", "jest_duplicate"])
def test_the_run_counts_and_the_file_column_count_tests_as_the_runner_does(project):
    # R2-12: the captured total says 3 passed; two of the three tests have one title (count 2).
    from jacked.testdiet import summary, views

    data = read_junit(fixture_reports(project), root=fixture_project(project), report_root=REPORT_ROOT)
    total = (Path(__file__).resolve().parents[1] / "fixtures" / "testdiet" / "reports" / f"{project}.total.txt")
    passed = int(re.search(r"(\d+) passed", total.read_text(encoding="utf-8")).group(1))  # the runner's own total
    assert summary.counts_of(data)["passed"] == passed == 3
    assert {row["file"]: row["tests"] for row in views._file_rows(data.tests)} == {"src/duplicate.test.js": passed}


def _mixed_duplicate(tmp_path: Path) -> Path:
    """The captured vitest_duplicate report with a failure in the first of its two tests with one title.

    vitest writes a failure as a <failure> element of its testcase (DOCS of capture.py), so only that element is
    added; each other byte is the capture.
    """
    text = fixture_reports("vitest_duplicate")[0].read_text(encoding="utf-8")
    first = '<testcase classname="src/duplicate.test.js" name="group &gt; reads a number" time="0.000858708">\n'
    assert text.count(first) == 1
    path = tmp_path / "mixed.xml"
    path.write_text(text.replace(first, first + '            <failure message="no" type="AssertionError">no'
                                                "</failure>\n"), encoding="utf-8")
    return path


def test_a_duplicate_title_with_one_failed_and_one_passed_test_counts_1_failed_and_1_passed(tmp_path):
    # R3-5: the case keeps a count per state, so the run counts are what the runner prints ("1 failed | 2 passed"),
    # not 2 failed (the merged state times the count, as dd46c952 gave).
    from jacked.testdiet import summary

    data = read_junit([_mixed_duplicate(tmp_path)], root=fixture_project("vitest_duplicate"), report_root=REPORT_ROOT)
    case = next(case for case in data.tests if case.count == 2)
    assert (case.state, case.state_counts) == ("failed", (("failed", 1), ("passed", 1)))
    counts = summary.counts_of(data)
    assert (counts["failed"], counts["passed"]) == (1, 2)
    # R3-13: the failing count is tests, not IDs: two failing tests with one title are 2.
    assert summary.failing_tests(data) == 1 and len(summary.failing_of(data)) == 1


def test_the_state_counts_survive_the_store_and_an_old_record_reads_as_one_state(tmp_path):
    # R3-5: a mixed case writes its state_counts; a case of one state writes none, so its record is as before.
    import gzip

    from jacked.testdiet import history
    from jacked.testdiet.model import CaseResult
    from tests._testdiet import store_run

    mixed = CaseResult("a", None, 0.1, "failed", "E", 2, 2, (("failed", 1), ("passed", 1)))
    plain = CaseResult("b", None, 0.1, "passed", None, 1)
    run_id = store_run(tmp_path, "20261127T100000", exit_code=1, tests=[mixed, plain], runner="vitest")
    assert history.load_tests(tmp_path, run_id).tests == (mixed, plain)
    raw = json.loads(gzip.decompress((tmp_path / history.RUNS / f"{run_id}{history.TESTS_SUFFIX}").read_bytes()))
    assert [sorted(case) for case in raw["tests"]][1] == sorted(
        ["id", "file", "seconds", "state", "failure_type", "attempts", "count"])
    assert raw["tests"][0]["state_counts"] == [["failed", 1], ["passed", 1]]
