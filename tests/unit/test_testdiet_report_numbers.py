"""Tests for the numbers of the report: the control, the saving, the noise, the share of time and the final gate.

Each test is a rule test on data: run data and run records in memory, no git and no process.
"""

from __future__ import annotations

import pytest

from jacked.testdiet import diet_numbers
from jacked.testdiet.model import SCHEMA, RunData, RunMeta, TreeId
from tests._testdiet import LOCAL_ID, make_case
from tests._testdiet_rules import no_processes
from tests.unit.test_testdiet_ledger import make_row

GATE = "e5" * 32


@pytest.fixture(autouse=True)
def _no_processes(monkeypatch):
    no_processes(monkeypatch)


def _data(*tests, runner: str = "pytest") -> RunData:
    return RunData(runner=runner, tests=tuple(make_case(test_id, None, seconds) for test_id, seconds in tests),
                   seconds_reported=None)


def _meta(run_id: str = "20261128T100000000000Z-0a0b0c0d", tree: str | TreeId = "ab" * 20, **over) -> RunMeta:
    fields = dict(id=run_id, started="2026-11-28T10:00:00Z", source="run", wall_seconds=100.0, exit_code=0,
                  verdict="passed", kind="full", label=None, runner="pytest", command_sha=GATE, inputs_sha=None,
                  machine="local", machine_id=LOCAL_ID,
                  tree=TreeId(commit="c1" * 20, tree=tree, clean=True) if isinstance(tree, str) else tree,
                  tree_changed=False, on_default_branch=None, counts=None, seconds_reported=None, load_start=1.0,
                  load_end=2.0, child_cpu_seconds=50.0, failing=(), flaky=(), failing_sig=None, folder=".",
                  schema=SCHEMA, test_seconds=10.0, interrupted=False, inputs_changed=None)
    fields.update(over)
    return RunMeta(**fields)


#: The file of each test: two unchanged files, the file of the cut row, and one production file next to them.
FILES = {"tests/test_a.py::test_one": "tests/test_a.py", "tests/test_a.py::test_two": "tests/test_a.py",
         "tests/test_b.py::test_three": "tests/test_b.py", "tests/test_cut.py::test_gone": "tests/test_cut.py",
         "tests/test_cut.py::test_kept": "tests/test_cut.py"}
BASE = _data(("tests/test_a.py::test_one", 2.0), ("tests/test_a.py::test_two", 3.0), ("tests/test_b.py::test_three", 5.0),
             ("tests/test_cut.py::test_gone", 6.0), ("tests/test_cut.py::test_kept", 4.0))
LEDGER = {"rows": [make_row("R001", "tests/test_cut.py::test_gone", keeper="tests/test_a.py::test_one")]}


def _final(scale: float, cut_side: float = 4.0) -> RunData:
    return _data(("tests/test_a.py::test_one", 2.0 * scale), ("tests/test_a.py::test_two", 3.0 * scale),
                 ("tests/test_b.py::test_three", 5.0 * scale), ("tests/test_cut.py::test_kept", cut_side))


# --------------------------------------------------------------------------- the control


def test_the_control_is_the_tests_in_no_row_and_in_no_changed_file():
    found = diet_numbers.control((BASE, _final(1.1)), LEDGER, frozenset({"tests/test_cut.py"}), FILES)
    assert (found.tests, found.seconds_before, found.seconds_after) == (3, 10.0, pytest.approx(11.0))
    assert found.ratio == pytest.approx(1.1)
    assert found.shared_change == ()


def test_a_changed_production_file_is_a_shared_change_of_the_control():
    # A shared fixture or production code can make every test faster: the report names it beside the control.
    changed = frozenset({"tests/test_cut.py", "src/calc.py", "tests/conftest.py"})
    found = diet_numbers.control((BASE, _final(0.5)), LEDGER, changed, FILES)
    assert found.shared_change == ("src/calc.py", "tests/conftest.py")
    assert found.ratio == pytest.approx(0.5)


def test_tests_beside_the_code_get_the_same_control():
    # A vitest file under src/ is a test file of its own: the control does not depend on where tests live. A speed
    # row of the b test changed its file and the production file beside it.
    files = {"src/a.test.ts > adds": "src/a.test.ts", "src/b.test.ts > subtracts": "src/b.test.ts"}
    base = _data(("src/a.test.ts > adds", 1.0), ("src/b.test.ts > subtracts", 2.0), runner="vitest")
    final = _data(("src/a.test.ts > adds", 1.0), ("src/b.test.ts > subtracts", 1.0), runner="vitest")
    ledger = {"rows": [make_row("R001", "src/b.test.ts > subtracts", mark="speed", kind=None)]}
    found = diet_numbers.control((base, final), ledger, frozenset({"src/b.test.ts", "src/b.ts"}), files)
    assert (found.tests, found.ratio, found.shared_change) == (1, 1.0, ("src/b.ts",))


def test_a_test_with_no_file_is_in_neither_group():
    # A Go or nextest ID names no file, so the branch cannot show that its file did not change.
    base, final = _data(("example.com/m.TestA", 3.0)), _data(("example.com/m.TestA", 1.0))
    found = diet_numbers.control((base, final), {"rows": []}, frozenset(), {})
    assert (found.tests, found.ratio, found.no_file) == (0, None, 1)
    assert diet_numbers.saving((base, final), found, 0.05).verdict == "not measurable"


# --------------------------------------------------------------------------- the saving


def _saving(final: RunData, noise: float | None):
    ctl = diet_numbers.control((BASE, final), LEDGER, frozenset({"tests/test_cut.py"}), FILES)
    return diet_numbers.saving((BASE, final), ctl, noise)


def test_a_saving_below_the_control_ratio_by_more_than_the_noise_is_reported():
    found = _saving(_final(1.0, cut_side=1.0), 0.1)   # touched: 10 s to 1 s; control 1.0
    assert (found.verdict, found.seconds_before, found.seconds_after) == ("saving", 10.0, 1.0)
    assert found.ratio == pytest.approx(0.1)


def test_a_saving_between_the_control_ratio_and_1_is_not_measurable():
    # Every test got faster (the control too): the cut shows no saving of its own.
    found = _saving(_final(0.4, cut_side=6.0), 0.05)   # control 0.4, touched 0.6
    assert found.verdict == "not measurable" and "control" in found.why


def test_a_saving_smaller_than_the_noise_is_not_measurable():
    found = _saving(_final(1.0, cut_side=9.0), 0.2)   # touched 0.9 against a control of 1.0, noise 20%
    assert found.verdict == "not measurable" and "noise" in found.why


def test_a_saving_with_no_noise_measure_is_not_measurable():
    found = _saving(_final(1.0, cut_side=1.0), None)
    assert (found.verdict, found.why) == ("not measurable", "noise not measured")


def _moved(row_after: float | None, noise: float):
    # The probe of the tail review: a row test gives its setup cost to a control test, the first next user of a
    # session fixture. The run total stays 105.0 s.
    control = {f"tests/test_k{n}.py::test_k": 0.1 for n in range(1000)}
    files = {test_id: test_id.split("::")[0] for test_id in [*control, "tests/test_row.py::test_row"]}
    base = _data(*control.items(), ("tests/test_row.py::test_row", 5.0))
    after = {**control, "tests/test_k0.py::test_k": 5.0}
    final = _data(*after.items(), *([("tests/test_row.py::test_row", row_after)] if row_after is not None else []))
    ledger = {"rows": [make_row("R001", "tests/test_row.py::test_row", mark="speed", kind=None)]}
    ctl = diet_numbers.control((base, final), ledger, frozenset({"tests/test_row.py"}), files)
    return diet_numbers.saving((base, final), ctl, noise)


@pytest.mark.parametrize("row_after, noise", [(0.1, 0.02), (0.1, 0.05), (None, 0.05)],
                         ids=["speed-noise-2", "speed-noise-5", "delete"])
def test_a_cost_that_moved_to_a_control_test_is_not_a_saving(row_after, noise):
    # My reading of the lead's ruling: the run total must fall by more than the noise too.
    found = _moved(row_after, noise)
    assert found.verdict == "not measurable" and "run total" in found.why, found


def test_a_jitter_of_a_small_touched_test_is_not_a_saving():
    # 0.40 s to 0.34 s beside 300 s of control that does not change: the run noise is 3%.
    files = {"tests/test_a.py::test_a": "tests/test_a.py", "tests/test_s.py::test_s": "tests/test_s.py"}
    base = _data(("tests/test_a.py::test_a", 300.0), ("tests/test_s.py::test_s", 0.40))
    final = _data(("tests/test_a.py::test_a", 300.0), ("tests/test_s.py::test_s", 0.34))
    ledger = {"rows": [make_row("R001", "tests/test_s.py::test_s", mark="speed", kind=None)]}
    ctl = diet_numbers.control((base, final), ledger, frozenset({"tests/test_s.py"}), files)
    found = diet_numbers.saving((base, final), ctl, 0.03)
    assert found.verdict == "not measurable" and "run total" in found.why, found


# --------------------------------------------------------------------------- the noise


def test_the_noise_is_the_widest_spread_of_the_clean_passed_repeats_of_the_gate():
    base = _meta()
    runs = [_meta(f"20261128T10000{n}000000Z-0a0b0c0d", tree="ab" * 20, test_seconds=s)
            for n, s in enumerate((10.0, 11.0))]
    runs += [_meta(f"20261128T11000{n}000000Z-0a0b0c0d", tree="cd" * 20, test_seconds=s)
             for n, s in enumerate((10.0, 13.0))]
    # Ruling 21: only clean, passed runs of the gate command on the machine of the baseline count.
    runs += [_meta("20261128T120000000000Z-0a0b0c0d", tree="cd" * 20, test_seconds=40.0, verdict="failed"),
             _meta("20261128T120001000000Z-0a0b0c0d", tree="cd" * 20, test_seconds=40.0, interrupted=True),
             _meta("20261128T120002000000Z-0a0b0c0d", tree="cd" * 20, test_seconds=40.0, machine_id="9" * 32),
             _meta("20261128T120003000000Z-0a0b0c0d", tree="cd" * 20, test_seconds=40.0, command_sha="f" * 64)]
    assert diet_numbers.noise_of(runs, base) == pytest.approx(0.3)


def test_the_noise_is_not_measured_with_no_repeat_runs():
    assert diet_numbers.noise_of([_meta()], _meta()) is None
    assert diet_numbers.noise_of([], _meta()) is None


# --------------------------------------------------------------------------- the share of time


def test_the_share_of_the_done_areas_and_each_remaining_file_largest_first():
    ledger = {"areas": {"a": {"files": ["tests/test_a.py"], "state": "done"},
                        "b": {"files": ["tests/test_b.py"], "state": "open"}}}
    base = _data(*[(test_id, case.seconds) for test_id, case in zip(FILES, BASE.tests)],
                 ("example.com/m.TestGo", 2.0), ("tests/test_d.py::test_slow", None))
    files = {**FILES, "tests/test_d.py::test_slow": "tests/test_d.py"}
    share = diet_numbers.time_share(ledger, base, files)
    assert (share["covered"], share["total"]) == (5.0, 22.0)
    assert share["share"] == pytest.approx(5.0 / 22.0)
    assert share["remaining"] == [{"file": "tests/test_cut.py", "tests": 2, "seconds": 10.0},
                                  {"file": "tests/test_b.py", "tests": 1, "seconds": 5.0},
                                  {"file": "tests/test_d.py", "tests": 1, "seconds": None},
                                  {"file": None, "tests": 1, "seconds": 2.0}]


# --------------------------------------------------------------------------- the final gate


def test_a_run_of_the_identity_of_the_baseline_on_another_tree_is_a_final_gate():
    assert diet_numbers.final_gate_problem(_meta(), _meta("20261128T110000000000Z-0a0b0c0d", tree="cd" * 20)) is None


@pytest.mark.parametrize("case, over, reason", [
    ("failed", {"verdict": "failed"}, "its verdict is failed"),
    ("conflict", {"verdict": "conflict"}, "its verdict is conflict"),
    ("tree-changed", {"tree_changed": True}, "the gate changed the tree"),
    ("targeted-command", {"kind": "targeted", "command_sha": "f" * 64}, "its gate command is different"),
    ("other-machine", {"machine_id": "9" * 32}, "it ran on a different machine"),
    ("uncommitted", {"tree": TreeId(commit="c1" * 20, tree="cd" * 20, clean=False)}, "changes that are not committed"),
], ids=lambda value: value if isinstance(value, str) else None)
def test_report_refuses_an_after_run_that_is_not_the_final_gate(case, over, reason):
    final = _meta("20261128T110000000000Z-0a0b0c0d", **{"tree": "cd" * 20, **over})
    found = diet_numbers.final_gate_problem(_meta(), final)
    assert found is not None and found.startswith("the run 20261128T110000000000Z-0a0b0c0d is not the final gate")
    assert reason in found
