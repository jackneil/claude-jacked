"""Tests for the HTML report of a test diet run: ``diet_report.render_report`` and ``jacked tests report``.

Each test renders a report from data in memory, with no git and no process. The flow tests of ``report`` are in
``test_testdiet_report_flow.py``.
"""

from __future__ import annotations


import pytest

from jacked.testdiet import diet_report, privacy
from jacked.testdiet.diet_numbers import Control, Saving
from jacked.testdiet.loss import LossReport
from jacked.testdiet.model import RunData
from tests._testdiet import LOCAL_ID, make_case
from tests._testdiet_coverage import GATE, LOST
from tests._testdiet_rules import no_processes
from tests.unit.test_testdiet_ledger import FAKE_MACHINE, make_row
from tests.unit.test_testdiet_report_numbers import _meta

BASE_ID = "20261128T090000000000Z-0a0b0c0d"
FINAL_ID = "20261128T100000000000Z-0a0b0c0d"
SECTIONS = ["facts", "proposed", "unproved", "rows", "failing-sets", "loss", "coverage", "changed", "numbers", "share"]


@pytest.fixture(autouse=True)
def _fixed_machine(monkeypatch):
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


def _rows() -> list[dict]:
    proved = make_row("R001", "tests/test_calc.py::test_adds", keeper="tests/test_keep.py::test_adds_again",
                      status="applied", batch=1, dead_code="the helper make_numbers",
                      proof={"method": "defect", "subject": "failed", "keeper": "failed", "commit": "c9" * 20})
    speed = make_row("R002", "tests/test_slow.py::test_wait", mark="speed", kind=None, status="applied", batch=1,
                     proof={"method": "defect", "subject": "failed", "after": "failed",
                            "commits": {"subject": "d1" * 20, "after": "d2" * 20}})
    plain = make_row("R003", "tests/test_calc.py::test_plain", status="proposed", keeper="tests/test_keep.py::k")
    guarded = make_row("R004", "tests/test_auth.py::test_login", status="proposed", keeper="tests/test_keep.py::k",
                       protected="security and access control")
    unproved = make_row("R005", "tests/test_calc.py::test_todo", keeper="tests/test_keep.py::k")
    return [proved, speed, plain, guarded, unproved]


def _ledger(**over) -> dict:
    value = {"version": 1, "scope": "full", "base_tree": "ab" * 20, "gate_command_sha": GATE, "baseline_run": BASE_ID,
             "id_command_sha": None, "coverage": None, "areas": {}, "batches": {}, "rows": _rows(),
             "failing_sets": [{"signature": "5a" * 32, "tests": ["tests/test_net.py::test_fetch"], "base": "failed",
                               "verdict": "known-failure", "row": None}]}
    value.update(over)
    return value


def _baseline():
    data = RunData(runner="pytest", seconds_reported=None, tests=(
        make_case("tests/test_calc.py::test_adds", "tests/test_calc.py", 2.0, "failed",
                  failure_type="AssertionError: the secret text of a failure"),
        make_case("tests/test_slow.py::test_wait", "tests/test_slow.py", 8.0)))
    return _meta(BASE_ID), data


def _final():
    return _meta(FINAL_ID, tree="cd" * 20, child_cpu_seconds=40.0, test_seconds=7.0), RunData(
        runner="pytest", seconds_reported=None, tests=(make_case("tests/test_slow.py::test_wait", None, 1.0),))


def _render(**over) -> str:
    fields = {"ledger": _ledger(), "baseline": _baseline(), "share": {"covered": 0.0, "total": 10.0, "share": 0.0,
                                                                       "remaining": []}}
    fields.update(over)
    return diet_report.render_report(diet_report.ReportInputs(**fields))


def _section(page: str, name: str) -> str:
    start = page.index(f'<section id="{name}">')
    return page[start:page.index("</section>", start)]


@pytest.fixture(autouse=True)
def _data_only(monkeypatch):
    no_processes(monkeypatch)


# --------------------------------------------------------------------------- the sections, on data


def test_the_sections_come_in_the_order_of_the_spec():
    page = _render()
    assert [page.index(f'<section id="{name}">') for name in SECTIONS] == sorted(
        page.index(f'<section id="{name}">') for name in SECTIONS)


def test_the_report_without_an_after_run_says_so_and_compares_no_times():
    page = _render()
    assert "no final gate: this report compares no times" in _section(page, "facts")
    assert "ratio" not in _section(page, "numbers")


def test_the_report_says_when_no_control_exists():
    control = Control(tests=0, seconds_before=None, seconds_after=None, ratio=None, shared_change=(), no_file=2)
    saving = Saving(seconds_before=10.0, seconds_after=1.0, ratio=0.1, verdict="not measurable", why="no control")
    numbers = _section(_render(final=_final(), control=control, saving=saving, noise=0.05), "numbers")
    assert "no control" in numbers and "2 tests have no file" in numbers


def test_the_report_says_noise_not_measured_with_no_repeat_runs():
    control = Control(tests=1, seconds_before=8.0, seconds_after=1.0, ratio=0.125, shared_change=("src/calc.py",))
    saving = Saving(seconds_before=2.0, seconds_after=0.0, ratio=0.0, verdict="not measurable",
                    why="noise not measured")
    numbers = _section(_render(final=_final(), control=control, saving=saving, noise=None), "numbers")
    assert "noise not measured" in numbers and "src/calc.py" in numbers and FINAL_ID in numbers


def test_the_report_says_coverage_not_run():
    assert "coverage not run" in _section(_render(), "coverage")


def test_the_report_shows_the_lost_lines_and_the_files_not_compared():
    block = {"before": {"xml_sha256": "ab" * 32, "tree": "ab" * 20}, "after": {"xml_sha256": "cd" * 32, "tree": "cd" * 20},
             "lost": [{"file": "src/calc.py", "lines": [*LOST, 20]}],
             "not_compared": [{"file": "src/a.py", "reason": "changed"}]}
    coverage = _section(_render(ledger=_ledger(coverage=block)), "coverage")
    assert "13-16, 20" in coverage and "src/a.py" in coverage and "changed in the branch" in coverage


def test_proposed_rows_come_first_with_the_protected_rows_at_the_top():
    page = _render()
    proposed = _section(page, "proposed")
    assert proposed.index("R004") < proposed.index("R003")
    assert "security and access control" in proposed and "R001" not in proposed
    assert page.index('<section id="proposed">') < page.index('<section id="rows">')


def test_the_report_lists_the_rows_that_need_a_proof_and_have_none():
    unproved = _section(_render(), "unproved")
    assert "R005" in unproved and "defect" in unproved and "R001" not in unproved


def test_the_report_shows_the_evidence_the_keeper_and_the_proof_of_each_cut():
    rows = _section(_render(), "rows")
    for text in ("tests/test_keep.py::test_adds_again", "the callers text of the row", "c9" * 20, "d2" * 20,
                 "subject failed", "R002", "speed"):
        assert text in rows, text


def test_the_report_shows_the_lines_of_loss_against_the_baseline_commit():
    loss = LossReport(base="b0" * 20, base_ref="b0" * 20, added=(), removed=("tests/test_a.py::test_gone",), net=-1,
                      fewer_assertions=("tests/test_a.py::test_thin",), skips_added=(),
                      moved=(("tests/test_a.py::test_old", "tests/test_b.py::test_old"),),
                      fewer_cases=(("tests/test_a.py::test_cases", 3, 2),),
                      not_read=(("tests/test_a.py::test_odd", "the body is not Python"),),
                      files_not_read=(("tests/link.py", "symlink"),))
    section = _section(_render(loss=loss), "loss")
    for text in ("b0" * 20, "test_gone", "test_thin", "tests/test_b.py::test_old", "3 to 2", "the body is not Python",
                 "tests/link.py"):
        assert text in section, text
    assert "loss not read: the base is gone" in _section(_render(loss_note="the base is gone"), "loss")


def test_the_report_lists_each_failing_set_with_its_verdict():
    section = _section(_render(), "failing-sets")
    assert "known-failure" in section and "tests/test_net.py::test_fetch" in section and "failed" in section


def test_the_report_gives_the_share_of_the_done_areas_and_each_remaining_file():
    share = {"covered": 6.0, "total": 24.0, "share": 0.25,
             "remaining": [{"file": "tests/test_b.py", "tests": 3, "seconds": 12.0},
                           {"file": "tests/test_c.py", "tests": 1, "seconds": None},
                           {"file": None, "tests": 2, "seconds": 6.0}]}
    section = _section(_render(share=share), "share")
    assert "25%" in section and section.index("tests/test_b.py") < section.index("tests/test_c.py")
    assert "2 tests with no file" in section


def test_the_report_lists_each_changed_file_that_holds_no_test():
    section = _section(_render(changed=(("src/clock.py", 1), ("src/net.py", 2))), "changed")
    assert "src/clock.py" in section and "src/net.py" in section and "the helper make_numbers" in section


def test_the_report_escapes_a_test_id_with_markup():
    row = make_row("R009", 'tests/test_x.py::test_<script>alert("x")</script>', keeper="tests/test_k.py::k")
    page = _render(ledger=_ledger(rows=[row]))
    assert "<script" not in page and "&lt;script&gt;" in page


def test_the_report_shows_a_control_or_format_character_of_a_value_as_an_escape():
    # A right-to-left override can turn a test ID around on the page where a person approves the cuts.
    test_id = "tests/test_x.py::test_\u202egnp.exe\u202c_ok\u2066\u200b\x00\x1b[2J\udcff"
    page = _render(ledger=_ledger(rows=[make_row("R009", test_id, keeper="tests/test_k.py::k")]))
    for ch in ("\u202e", "\u202c", "\u2066", "\u200b", "\x00", "\x1b", "\udcff"):
        assert ch not in page, repr(ch)
    assert "\\u202e" in page and page.encode("utf-8")


def test_the_report_loads_nothing_from_the_network():
    page = _render(final=_final()).lower()
    for text in ("http", "src=", "@import", "url(", "<link", "<script"):
        assert text not in page, text


def test_the_report_has_no_em_dash_and_no_failure_text():
    page = _render(final=_final())
    assert "—" not in page and "secret text" not in page and "AssertionError" not in page


def test_the_report_shows_the_machine_label_and_never_the_machine_identity():
    page = _render(final=_final())
    assert "local" in _section(page, "facts") and LOCAL_ID not in page
