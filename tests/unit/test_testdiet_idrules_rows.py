"""The rules of each row of a batch and of the test IDs, on data in memory: no git, no store and no process.

Each test gives ``reconcile.rule_problems`` two ID sets and a ledger, as ``jacked tests ids`` gives them after it
reads the refs of the batch. The rules are the static rules of the rows that count at the batch, the rows that
cannot be read, and the accounting of the test IDs (``idrules``). test_testdiet_idrules.py holds the truth table of
the accounting; the end-to-end tests of ``ids`` are in test_testdiet_collect_reconcile.py and the other collect
modules.
"""

from __future__ import annotations

import pytest

from jacked.testdiet import ledger_rows, privacy
from jacked.testdiet.idset import Sides
from tests._testdiet_rules import DATA_TOP, data_side, no_processes, rules, rules_of
from tests.unit.test_testdiet_collect import (
    BASE_IDS,
    NEW,
    SHAPE,
    SUBTRACTS,
    applied,
    has,
    static_merge_line,
    texts,
)
from tests.unit.test_testdiet_ledger import FAKE_MACHINE, KEEPER, OLD, SUBJECT, make_ledger, make_row


@pytest.fixture(autouse=True)
def _data_only(monkeypatch):
    no_processes(monkeypatch)
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


def check_rules(before, after, rows, batch: int = 1, **fields):
    """The rules of batch ``batch`` with a ledger of ``rows`` and two collections: ``rules`` of ``make_ledger``."""
    return rules(make_ledger(None, rows, **fields), before, after, batch)


def test_a_later_batch_can_restore_a_test_that_an_earlier_batch_deleted():
    # The delete rule reads the rows of batch N: the delete row of batch 1 is history at batch 2.
    r1 = applied("R001", SHAPE, kind="shape", batch=1, keeper=None)
    r2 = make_row("R002", SHAPE, "retain", None, status="applied", batch=2, restore_reason="it guards a real bug")
    assert check_rules(BASE_IDS - {SHAPE}, BASE_IDS, [r1, r2], batch=2) == []


def test_a_second_test_with_an_id_that_was_there_is_new_and_needs_a_row():
    added = check_rules(BASE_IDS, [*BASE_IDS, SHAPE], [])
    assert texts(added) == [f"1 more test has the ID {SHAPE} after batch 1, and no applied row of batch 1 names it "
                            "in renamed_to or restores it"]


def test_a_removal_with_no_row_is_a_problem():
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBJECT}, [])
    assert texts(problems) == [f"the test {SUBJECT} is gone after batch 1, and no applied delete, consolidate or "
                               "rename row of batch 1 names it"]


def test_an_applied_delete_row_whose_test_is_still_collected_is_a_problem():
    problems = check_rules(BASE_IDS, BASE_IDS, [applied("R001", SUBJECT)])
    assert texts(problems, "R001") == [f"the row deletes the test {SUBJECT}, and the test is still in the tests "
                                       "after batch 1"]


def test_a_planned_row_of_a_later_batch_is_not_a_problem():
    rows = [applied("R001", SUBJECT), make_row("R002", SUBJECT.replace("adds", "subtracts"), batch=2,
                                               keeper=KEEPER)]
    assert check_rules(BASE_IDS, BASE_IDS - {SUBJECT}, rows) == []


def test_a_proposed_row_whose_test_was_removed_is_a_problem():
    row = make_row("R001", SUBJECT, keeper=KEEPER, status="proposed", protected="security")
    assert check_rules(BASE_IDS, BASE_IDS, [row]) == []
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBJECT}, [row])
    assert texts(problems, "R001") == [f"the row is proposed, so its test {SUBJECT} must stay, and it is not in the "
                                       "tests after batch 1"]
    assert has(problems, None, f"the test {SUBJECT} is gone after batch 1")


def test_a_consolidation_that_renames_tests_passes_with_the_map():
    row = applied("R001", SUBTRACTS, mark="consolidate", kind="shape", renamed_to=[NEW])
    assert check_rules(BASE_IDS, BASE_IDS - {SUBTRACTS} | {NEW}, [row]) == []


def test_a_split_of_one_test_into_two_passes_with_a_list_of_new_ids():
    new = [f"{NEW}[ints]", f"{NEW}[floats]"]
    row = applied("R001", SUBTRACTS, mark="consolidate", kind="shape", renamed_to=new)
    assert check_rules(BASE_IDS, BASE_IDS - {SUBTRACTS} | set(new), [row]) == []
    assert has(check_rules(BASE_IDS, BASE_IDS - {SUBTRACTS} | {new[0]}, [row]), "R001", new[1])


def _onto_line(old: str, new: str) -> str:
    return (f"the row renames 1 test of {old} away, so its new ID {new} must gain 1 in batch 1, and it gained 0: a "
            "rename keeps the count of its tests, and only a consolidate row can merge tests")


def test_a_rename_onto_a_test_that_already_exists_is_a_problem():
    # Spec F2: a retain "rename" onto a test that is there removes the subject past every gate of a cut. R5-2: the
    # count rule refuses it (the new ID gains nothing); a rename onto an ID that gains its test is allowed. The
    # protected form gets the line of the rename gate too (test_testdiet_collect_reconcile.py: it reads the bodies).
    row = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[KEEPER])
    assert texts(check_rules(BASE_IDS, BASE_IDS - {SUBJECT}, [row]), "R001") == [_onto_line(SUBJECT, KEEPER)]


@pytest.mark.parametrize("mark", ["fix", "speed", "consolidate"])
def test_a_rename_of_any_mark_onto_a_test_that_already_exists_is_a_problem(mark):
    row = applied("R001", SUBTRACTS, mark=mark, kind="shape" if mark == "consolidate" else None,
                  renamed_to=[SHAPE])
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBTRACTS}, [row])
    if mark == "consolidate":  # a merge gives one test, and none came in
        assert texts(problems) == [f"the rows of batch 1 give the ID {SHAPE} 1 test, and 0 came in"]
    else:
        assert texts(problems) == [_onto_line(SUBTRACTS, SHAPE)]


def test_a_chain_of_renames_in_one_batch_passes():
    # SUBTRACTS takes the ID of SHAPE, and SHAPE gets a new ID: SHAPE is renamed away in the same batch.
    first = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[SHAPE])
    second = applied("R002", SHAPE, mark="retain", kind=None, renamed_to=[NEW])
    assert check_rules(BASE_IDS, BASE_IDS - {SUBTRACTS} | {NEW}, [first, second]) == []


def test_a_row_that_renames_a_test_to_its_own_id_cannot_open_a_rename_onto_it():
    # Security review of 2f9b5611: KEEPER -> [KEEPER] put KEEPER in the renamed-away set, so the rename
    # SUBJECT -> [KEEPER] passed, and SUBJECT left with no cut.
    onto = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[KEEPER])
    itself = applied("R002", KEEPER, mark="retain", kind=None, renamed_to=[KEEPER])
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBJECT}, [onto, itself])
    assert texts(problems, "R002") == [
        f"the row names its own test {KEEPER} in renamed_to: a rename gives a test a new ID"]
    assert texts(problems, "R001") == [_onto_line(SUBJECT, KEEPER)]


def test_a_removal_after_a_restore_needs_a_new_row():
    # Ruling 52: a row explains only its own batch, so neither the delete row of batch 1 nor the restore of batch 2
    # explains a removal in batch 3.
    r1 = applied("R001", SHAPE, kind="shape", batch=1, keeper=None)
    r2 = make_row("R002", SHAPE, "retain", None, status="applied", batch=2, restore_reason="it guards a real bug")
    assert texts(check_rules(BASE_IDS, BASE_IDS - {SHAPE}, [r1, r2], batch=3)) == [
        f"the test {SHAPE} is gone after batch 3, and no applied delete, consolidate or rename row of batch 3 "
        "names it"]


def test_a_removal_after_a_rename_gave_the_id_to_another_test_needs_a_new_row():
    # The ID went away in batch 1 (R001) and came back in batch 2 as the new ID of SUBTRACTS (R002). Ruling 52: the
    # rows of batches 1 and 2 do not explain its removal in batch 3.
    first = applied("R001", SHAPE, mark="retain", kind=None, renamed_to=[NEW], batch=1)
    second = applied("R002", SUBTRACTS, mark="retain", kind=None, renamed_to=[SHAPE], batch=2)
    assert texts(check_rules(BASE_IDS, BASE_IDS - {SHAPE}, [first, second], batch=3)) == [
        f"the test {SHAPE} is gone after batch 3, and no applied delete, consolidate or rename row of batch 3 "
        "names it"]


def test_ids_refuses_a_counted_row_that_breaks_a_static_rule():
    # R2-3: a protected cut must be proposed. ids now runs the static rules on the rows that it counts, so a
    # protected test cannot go out with an applied delete row and wait for ledger verify to notice.
    protected = applied("R001", SUBJECT, protected="security")
    empty = applied("R002", SUBTRACTS, kind="shape", keeper=None, detects="")
    later = make_row("R003", OLD, kind="shape", batch=2, detects="")  # planned, batch 2: left to ledger verify
    found = check_rules(BASE_IDS, BASE_IDS - {SUBJECT, SUBTRACTS}, [protected, empty, later])
    assert texts(found, "R001") == ["a protected delete row must have the status proposed"]
    assert texts(found, "R002") == ["the evidence field detects is empty"]
    assert texts(found, "R003") == []


def test_two_consolidate_rows_can_merge_two_tests_into_one_new_test():
    # R2-2: ids and ledger verify agree on one ledger (ledger_rows._renames: two consolidate rows can merge).
    rows = [applied(f"R00{i}", test_id, mark="consolidate", kind="shape", renamed_to=[NEW])
            for i, test_id in ((1, SUBJECT), (2, SUBTRACTS))]
    assert check_rules(BASE_IDS, (BASE_IDS - {SUBJECT, SUBTRACTS}) | {NEW}, rows) == []
    assert ledger_rows.static_problems(make_ledger(None, rows), DATA_TOP) == []


def test_a_retain_rename_and_a_consolidate_onto_one_new_id_are_refused():
    # Ruling 46: the retain row is a part of a merge, which only consolidate rows can make.
    rows = [applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[NEW]),
            applied("R002", SUBTRACTS, mark="consolidate", kind="shape", renamed_to=[NEW])]
    problems = check_rules(BASE_IDS, (BASE_IDS - {SUBJECT, SUBTRACTS}) | {NEW}, rows)
    assert texts(problems, None) == [] and texts(problems, "R001") == [static_merge_line(NEW)]
    assert texts(problems, "R002") == []


def test_two_speed_rows_cannot_merge_two_protected_tests():
    # R3-3, the reviewer's probe at 101132cf: two applied speed rows of protected tests name one NEW, and the after
    # side holds one NEW. reconcile and the static rules gave no problem, so a protected test left with no proposal.
    rows = [applied(f"R00{i}", test_id, mark="speed", kind=None, renamed_to=[NEW], protected="security")
            for i, test_id in ((1, SUBJECT), (2, SUBTRACTS))]
    problems = check_rules(BASE_IDS, (BASE_IDS - {SUBJECT, SUBTRACTS}) | {NEW}, rows)
    assert static_merge_line(NEW) in texts(problems, "R001") and static_merge_line(NEW) in texts(problems, "R002")


def heir_line(test_id: str, key: str, batch: int, old: str) -> str:
    """The line of a row of an ID that an earlier protected row renamed to (F4 of the review)."""
    return (f"the test {test_id} is protected: the protected row {key} of batch {batch} renamed {old} to it, so this "
            "row needs protected, as each row of a protected test does")


#: F4 of the review: batch 1 renames the protected SUBTRACTS to NEW with the same body; NEW is protected from then on.
HEIR, SECOND_HEIR = "tests/test_calc.py::test_other_name", "tests/test_calc.py::test_third_name"


@pytest.mark.parametrize("later", ["delete", "consolidate", "retain-rename", "speed-split"])
def test_a_test_that_a_protected_row_renamed_stays_protected_in_a_later_batch(later):
    rename = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW], protected="security")
    row = {"delete": applied("R002", NEW, batch=2),
           "consolidate": applied("R002", NEW, mark="consolidate", batch=2),
           "retain-rename": applied("R002", NEW, mark="retain", kind=None, renamed_to=[HEIR], batch=2),
           "speed-split": applied("R002", NEW, mark="speed", kind=None, renamed_to=[HEIR, SECOND_HEIR], batch=2)}[later]
    after = (BASE_IDS - {SUBTRACTS}) | ({HEIR} if "rename" in later or "split" in later else set())
    after |= {SECOND_HEIR} if later == "speed-split" else set()
    problems = check_rules((BASE_IDS - {SUBTRACTS}) | {NEW}, after, [rename, row], batch=2)
    assert heir_line(NEW, "R001", 1, SUBTRACTS) in texts(problems, "R002"), texts(problems)


def test_a_protected_heir_row_gets_the_gates_of_a_protected_row():
    # With protected on the later row, the cut gate applies (a protected delete must be proposed) and the heir line
    # goes. A row of the heir that cuts and renames nothing, and a row of batch 1 itself, need no protected.
    rename = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW], protected="security")
    cut = applied("R002", NEW, batch=2, protected="security")
    problems = check_rules((BASE_IDS - {SUBTRACTS}) | {NEW}, BASE_IDS - {SUBTRACTS}, [rename, cut], batch=2)
    assert "a protected delete row must have the status proposed" in texts(problems, "R002"), texts(problems)
    assert not any("needs protected" in text for text in texts(problems)), texts(problems)
    kept = applied("R002", NEW, mark="tier", kind=None, batch=2, tier_runner="nightly", tier_cadence="each night")
    problems = check_rules((BASE_IDS - {SUBTRACTS}) | {NEW}, (BASE_IDS - {SUBTRACTS}) | {NEW}, [rename, kept], batch=2)
    assert not any("needs protected" in text for text in texts(problems)), texts(problems)


@pytest.mark.parametrize("mark", ["retain", "consolidate"])
def test_one_row_whose_new_id_has_two_tests_after_the_batch(mark):
    # R3-11, and ruling 46 as amended in round 4: a rename of one test gives its new ID one test (it keeps the
    # count), and a consolidate row gives one, so the second test of that ID has no row. The count is the rule:
    # the old line "2 tests have its new ID" is gone (a rename of two duplicates to two tests is no merge).
    kind = "shape" if mark == "consolidate" else None
    row = applied("R001", SUBJECT, mark=mark, kind=kind, renamed_to=[NEW])
    problems = check_rules(BASE_IDS, [*(BASE_IDS - {SUBJECT}), NEW, NEW], [row])
    assert texts(problems) == [f"2 tests with the ID {NEW} are new after batch 1, and the rows of batch 1 give that "
                               "ID 1: 1 more test has no row"]


def test_a_self_rename_does_not_explain_a_removal():
    itself = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[SUBJECT])
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBJECT}, [itself])
    assert any(text.startswith(f"the test {SUBJECT} is gone after batch 1") for text in texts(problems, None))


def test_two_renames_onto_one_new_id_are_refused_as_ledger_verify_refuses_them():
    # The security review of 2f9b5611: two retain rows onto one new ID with one test after. ids runs the
    # static rule of ledger verify (R2-3), so ids and verify give one answer, with one or two tests after.
    first = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[NEW])
    second = applied("R002", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW])
    after = BASE_IDS - {SUBJECT, SUBTRACTS} | {NEW}
    line = static_merge_line(NEW)
    for after_side in (after, [*after, NEW]):
        problems = check_rules(BASE_IDS, after_side, [first, second])
        assert line in texts(problems, "R001") and line in texts(problems, "R002")
    static = ledger_rows.static_problems(make_ledger(None, [first, second]), DATA_TOP)
    assert line in texts(static, "R001") and line in texts(static, "R002")


def test_a_consolidate_row_whose_test_is_still_there_is_a_problem():
    # Spec M3: the ledger claims a consolidation that did not happen.
    row = applied("R001", SUBTRACTS, mark="consolidate", kind="covered")
    assert texts(check_rules(BASE_IDS, BASE_IDS, [row]), "R001") == [
        f"the row consolidates the test {SUBTRACTS}, and the test is still in the tests after batch 1"]


@pytest.mark.parametrize("mark,verb", [("delete", "cuts"), ("consolidate", "cuts"), ("retain", "renames")])
def test_a_row_of_the_batch_for_a_test_that_was_not_there_before_is_a_problem(mark, verb):
    # Spec M1 (its row half): the test of a cut or of a rename of batch N must be a test before batch N.
    ghost = "tests/test_calc.py::test_never_there"
    over = {"renamed_to": [NEW]} if mark == "retain" else {}
    row = applied("R001", ghost, mark=mark, kind=None if mark == "retain" else "covered", **over)
    after = BASE_IDS | {NEW} if mark == "retain" else BASE_IDS
    assert has(check_rules(BASE_IDS, after, [row]), "R001",
               f"the row {verb} the test {ghost}, and it is not a test before batch 1")


def test_an_added_id_that_no_row_names_is_a_problem():
    problems = check_rules(BASE_IDS, BASE_IDS | {NEW}, [])
    assert texts(problems) == [f"the test {NEW} is new after batch 1, and no applied row of batch 1 names it in "
                               "renamed_to or restores it"]


def test_a_renamed_to_that_is_not_collected_after_is_a_problem():
    row = applied("R001", SUBTRACTS, mark="consolidate", kind="shape", renamed_to=[NEW])
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBTRACTS}, [row])
    assert texts(problems, "R001") == [f"the new ID {NEW} of renamed_to is not in the tests after batch 1"]


def test_a_keeper_that_does_not_exist_after_the_batch_is_a_problem():
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBJECT, KEEPER}, [applied("R001", SUBJECT)])
    assert texts(problems, "R001") == [f"the keeper {KEEPER} is not in the tests after batch 1"]


def test_a_keeper_that_did_not_pass_in_the_after_run_is_a_problem():
    after_ids = BASE_IDS - {SUBJECT}
    for state in ("failed", "skipped", "flaky"):
        states = {test_id: "passed" for test_id in after_ids} | {KEEPER: state}
        sides = Sides(data_side(BASE_IDS), data_side(after_ids, states=states))
        problems = rules_of(sides, make_ledger(None, [applied("R001", SUBJECT)]), 1)
        assert texts(problems, "R001") == [f"the keeper {KEEPER} is {state} in the after run; a keeper must pass"]
    states = {test_id: "passed" for test_id in after_ids}
    sides = Sides(data_side(BASE_IDS), data_side(after_ids, states=states))
    assert rules_of(sides, make_ledger(None, [applied("R001", SUBJECT)]), 1) == []


def test_a_later_batch_can_cut_a_test_that_an_earlier_batch_renamed():
    stable = "tests/test_calc.py::test_adds_ints"
    rows = [applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[stable]),
            applied("R002", stable, batch=2)]
    first = BASE_IDS - {SUBJECT} | {stable}
    assert check_rules(BASE_IDS, first, rows[:1]) == []
    assert check_rules(first, first - {stable}, rows, batch=2) == []


def test_a_restore_batch_passes_only_with_the_reason_of_the_restore():
    restored = applied("R001", SUBJECT, mark="retain", kind="covered", batch=2,
                       restore_reason="the coverage diff showed that add lost its only test")
    before = BASE_IDS - {SUBJECT}
    assert check_rules(before, BASE_IDS, [restored], batch=2) == []
    no_reason = dict(restored, restore_reason=None)
    assert has(check_rules(before, BASE_IDS, [no_reason], batch=2), None, f"the test {SUBJECT} is new after batch 2")
    assert has(check_rules(before, before, [restored], batch=2), "R001",
               f"the row restores the test {SUBJECT}, and it is not in the tests after batch 2")


def test_a_row_that_the_static_check_refuses_is_named_and_not_counted():
    row = applied("R001", SUBJECT, proof="not an object")
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBJECT}, [row])
    assert has(problems, "R001", "the row cannot be read, so the ID check cannot count it")
    assert has(problems, None, f"the test {SUBJECT} is gone after batch 1")


def test_an_added_id_that_only_an_earlier_batch_names_is_a_problem():
    # Ruling 3, its added-ID half: the renamed_to of a row of batch 1 is history at batch 2.
    early = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW], batch=1)
    assert has(check_rules(BASE_IDS, BASE_IDS | {NEW}, [early], batch=2), None, f"the test {NEW} is new after batch 2")


def test_a_batch_that_removes_the_keeper_of_an_earlier_row_is_a_problem():
    # Quality F8 (b): the keeper of a covered cut of batch 1 must stay after batch 2. This also kills the
    # mutant "counted_rows reads only batch N".
    first = applied("R001", SUBTRACTS, kind="covered", keeper=KEEPER, batch=1)
    second = applied("R002", KEEPER, kind="shape", keeper=None, batch=2)
    problems = check_rules(BASE_IDS - {SUBTRACTS}, BASE_IDS - {SUBTRACTS, KEEPER}, [first, second], batch=2)
    assert texts(problems, "R001") == [f"the keeper {KEEPER} is not in the tests after batch 2"]


@pytest.mark.parametrize("case", ["planned", "earlier", "not-retain"])
def test_a_restore_needs_an_applied_retain_row_of_the_batch(case):
    over = {"planned": {"status": "planned", "batch": 2}, "earlier": {"status": "applied", "batch": 1},
            "not-retain": {"status": "applied", "batch": 2}}[case]
    row = make_row("R001", SHAPE, "fix" if case == "not-retain" else "retain", None,
                   restore_reason="it guards a real bug", **over)
    assert has(check_rules(BASE_IDS - {SHAPE}, BASE_IDS, [row], batch=2), None, f"the test {SHAPE} is new after batch 2")


@pytest.mark.parametrize("number", [0, -1])
def test_an_applied_row_with_a_batch_below_1_cannot_be_read_and_explains_no_removal(number):
    # The advisor's check of R2-1: batch 0 and -1 have no entry, so history never reads them. The row shape check
    # refuses the row, so it is never counted (test_testdiet_collect_history.py has the flow of ids).
    row = make_row("R009", SUBJECT, mark="retain", kind=None, status="applied", batch=number, renamed_to=[KEEPER])
    problems = check_rules(BASE_IDS, BASE_IDS - {SUBJECT}, [row], batch=2)
    assert has(problems, "R009", "the row cannot be read, so the ID check cannot count it")
    assert has(problems, None, f"the test {SUBJECT} is gone after batch 2, and no applied delete")

