"""The exact two-way accounting of the ID rules of a batch: the truth table of round 4 (rulings 38, 46, 47 and 52).

Each case is one batch: the before and after sides (multisets, ruling 38),
the rows, and the full set of lines that the rules of the batch must give
(``reconcile.rule_problems``, in memory: no git and no process). An empty
set is a batch that passes. The rules:

- Each removal and each arrival of a test is explained, exactly.
- A row that is not consolidate keeps the count: when its old ID loses c
  tests (before minus after, plus the arrivals that other rows claim into
  that ID), each of its new IDs gains exactly c. A rename cycle uses the
  count before the batch.
- A consolidate row merges: each of its new IDs gains exactly one test,
  and two or more consolidate rows that name one new ID share that test.
- A restore claims the arrivals of its ID that are left after the claims
  of the other rows. There must be at least one: the restored test is
  added in batch N.
- A row explains only the removals and the arrivals of its own batch.
"""

from __future__ import annotations

import pytest

from tests._testdiet_rules import no_processes, rules
from tests.unit.test_testdiet_collect import BASE_IDS, NEW, SUBTRACTS, applied, static_merge_line
from tests.unit.test_testdiet_ledger import SUBJECT, make_ledger, make_row

A, B, X = SUBJECT, SUBTRACTS, NEW
Y = "tests/test_calc.py::test_math_two"
Z = "tests/test_calc.py::test_new"
C = "tests/test_calc.py::test_c"
W = "tests/test_calc.py::test_w"
BASE = sorted(BASE_IDS)
REASON = "the coverage diff showed that it guards a real bug"


@pytest.fixture(autouse=True)
def _no_processes(monkeypatch):
    no_processes(monkeypatch)


def _without(ids, *gone):
    """``ids`` with one test of each ID of ``gone`` taken out (a multiset difference)."""
    found = list(ids)
    for test_id in gone:
        found.remove(test_id)
    return found


def _chain_line(new, old):
    return (f"the new ID {new} of this row is renamed again in batch 1: a split of the tests of {old} names the final "
            "IDs of its tests")


def _consolidate(key, test_id, new, **over):
    return applied(key, test_id, mark="consolidate", kind="shape", renamed_to=[new], **over)


def _rename(key, test_id, news, mark="retain"):
    return applied(key, test_id, mark=mark, kind=None, renamed_to=list(news))


def _restore(key, test_id):
    return make_row(key, test_id, "retain", None, status="applied", batch=2, restore_reason=REASON)


def _protected_line(mark):
    return f"a protected {mark} row must have the status proposed"


def _count_line(count, old, new, gained):
    return (f"the row renames {count} tests of {old} away, so its new ID {new} must gain {count} in batch 1, and it "
            f"gained {gained}: a rename keeps the count of its tests, and only a consolidate row can merge tests")


RESTORE_LINE = (f"the row restores the test {A}, and batch 2 added no test of that ID that another row does not claim: "
                "the restored test must be added in batch 2")

#: name: (the rows, the before side, the after side, the batch, the set of (row key or None, line))
CASES = {
    "T1-two-consolidates-share-one-new-test": (
        lambda: [_consolidate("R001", A, X), _consolidate("R002", B, X)],
        BASE, [*_without(BASE, A, B), X], 1, set()),
    "T2-two-speed-rows-merge": (
        lambda: [_rename("R001", A, [X], "speed"), _rename("R002", B, [X], "speed")],
        BASE, [*_without(BASE, A, B), X, X], 1, {("R001", static_merge_line(X)), ("R002", static_merge_line(X))}),
    "T3-a-rename-of-two-duplicates-keeps-the-count": (
        lambda: [_rename("R001", A, [X])], [*BASE, A], [*_without(BASE, A), X, X], 1, set()),
    "T4-a-rename-of-two-duplicates-to-one-test": (
        lambda: [_rename("R001", A, [X])], [*BASE, A], [*_without(BASE, A), X], 1,
        {("R001", _count_line(2, A, X, 1))}),
    "T5-a-consolidate-of-two-duplicates": (
        lambda: [_consolidate("R001", A, X)], [*BASE, A], [*_without(BASE, A), X], 1, set()),
    "T6-a-split-of-one-test": (
        lambda: [_rename("R001", A, [X, Y], "speed")], BASE, [*_without(BASE, A), X, Y], 1, set()),
    "T7-a-split-of-two-duplicates": (
        lambda: [_rename("R001", A, [X, Y], "speed")], [*BASE, A], [*_without(BASE, A), X, X, Y, Y], 1, set()),
    "T8-a-restore-whose-arrival-another-row-claims": (
        lambda: [_restore("R001", A), dict(_rename("R002", B, [A]), batch=2)],
        _without(BASE, A), [*_without(BASE, A, B), A], 2, {("R001", RESTORE_LINE)}),
    "T9-a-restore-of-a-test-that-was-not-added": (
        lambda: [_restore("R001", A)], BASE, BASE, 2, {("R001", RESTORE_LINE)}),
    "T10-a-rename-whose-new-id-gains-nothing": (
        lambda: [_rename("R001", A, [X])], BASE, _without(BASE, A), 1,
        {("R001", f"the new ID {X} of renamed_to is not in the tests after batch 1")}),
    "T11-an-arrival-with-no-row": (
        lambda: [], BASE, [*BASE, Z], 1,
        {(None, f"the test {Z} is new after batch 1, and no applied row of batch 1 names it in renamed_to or "
                "restores it")}),
    "T12-a-removal-with-no-row": (
        lambda: [], BASE, _without(BASE, A), 1,
        {(None, f"the test {A} is gone after batch 1, and no applied delete, consolidate or rename row of batch 1 "
                "names it")}),
    "T13-one-delete-row-of-two-duplicates": (
        lambda: [applied("R001", A, kind="shape", keeper=None)], [*BASE, A], _without(BASE, A), 1, set()),
    "T14-a-protected-merge-of-two-consolidates": (
        lambda: [_consolidate("R001", A, X, protected="security"), _consolidate("R002", B, X)],
        BASE, [*_without(BASE, A, B), X], 1, {("R001", _protected_line("consolidate"))}),
    "T14-a-protected-consolidate-of-two-duplicates": (
        lambda: [_consolidate("R001", A, X, protected="security")], [*BASE, A], [*_without(BASE, A), X], 1,
        {("R001", _protected_line("consolidate"))}),
    "T14-a-protected-delete-of-two-duplicates": (
        lambda: [applied("R001", A, kind="shape", keeper=None, protected="security")], [*BASE, A],
        _without(BASE, A), 1, {("R001", _protected_line("delete"))}),
    "T14-a-proposed-protected-delete-keeps-its-tests": (
        lambda: [make_row("R001", A, kind="shape", protected="security", status="proposed", batch=1)],
        [*BASE, A], [*BASE, A], 1, set()),
    # Ruling 52: the delete row of batch 1 cut one test of two with the ID A. It does not explain the removal of the
    # second one in batch 2: batch 2 needs its own row.
    "T15-a-cut-row-explains-only-its-own-batch": (
        lambda: [applied("R001", A, kind="shape", keeper=None)], BASE, _without(BASE, A), 2,
        {(None, f"the test {A} is gone after batch 2, and no applied delete, consolidate or rename row of batch 2 "
                "names it")}),
    # Ruling 46, amended after round 4: rows that are not consolidate and share one old ID split its gross loss. Each
    # row r claims c_r of 1 at least, each new ID of r gains exactly c_r, and the c_r add up to the gross loss.
    "T16-two-renames-split-two-duplicates": (
        lambda: [_rename("R001", A, [X]), _rename("R002", A, [Y])], [*BASE, A], [*_without(BASE, A), X, Y], 1, set()),
    "T17-one-split-row-over-two-duplicates": (
        lambda: [_rename("R001", A, [X, Y])], [*BASE, A], [*_without(BASE, A), X, X, Y, Y], 1, set()),
    "T18-a-split-row-that-claims-no-test": (
        lambda: [_rename("R001", A, [X]), _rename("R002", A, [Y])], [*BASE, A], [*_without(BASE, A), X, X], 1,
        {("R002", f"the new ID {Y} of renamed_to is not in the tests after batch 1")}),
    "T18-two-split-rows-that-claim-more-than-the-loss": (
        lambda: [_rename("R001", A, [X]), _rename("R002", A, [Y])], [*BASE, A], [*_without(BASE, A), X, X, Y], 1,
        {(None, f"the rows R001 and R002 split the tests of {A}: they claim 3 tests, and batch 1 took 2 tests of that "
                "ID: a split claims each test of its old ID one time")}),
    # Ruling 46, amended again: the cut rows of an old ID take what is left of its gross loss after the claims of the
    # rows that are not consolidate, and each cut row takes one test at least.
    "T19-a-delete-and-a-rename-of-two-duplicates": (
        lambda: [applied("R001", A, kind="shape", keeper=None), _rename("R002", A, [X])], [*BASE, A],
        [*_without(BASE, A), X], 1, set()),
    "T20-a-delete-that-takes-no-test": (
        lambda: [applied("R001", A, kind="shape", keeper=None), _rename("R002", A, [X])], BASE,
        [*_without(BASE, A), X], 1,
        {("R001", f"the row deletes the test {A}, and it takes no test: the other rows of batch 1 claim each test of "
                  "that ID that the batch took")}),
    # R5-2: each cross-row static rule reads one batch (ruling 52). Two cut rows of one ID are allowed, in one batch or
    # in two, and the accounting gives each one test at least.
    "R5-2a-a-delete-of-a-in-batch-1": (
        lambda: [applied("R001", A, kind="shape", keeper=None), applied("R002", A, kind="shape", keeper=None, batch=2)],
        [*BASE, A], BASE, 1, set()),
    "R5-2a-a-delete-of-a-in-batch-2": (
        lambda: [applied("R001", A, kind="shape", keeper=None), applied("R002", A, kind="shape", keeper=None, batch=2)],
        BASE, _without(BASE, A), 2, set()),
    "R5-2b-two-deletes-of-a-in-one-batch": (
        lambda: [applied("R001", A, kind="shape", keeper=None), applied("R002", A, kind="shape", keeper=None)],
        [*BASE, A], _without(BASE, A), 1, set()),
    "R5-2c-two-deletes-of-one-test": (
        lambda: [applied("R001", A, kind="shape", keeper=None), applied("R002", A, kind="shape", keeper=None)],
        BASE, _without(BASE, A), 1,
        {("R002", f"the row deletes the test {A}, and it takes no test: the other rows of batch 1 claim each test of "
                  "that ID that the batch took")}),
    "R5-2d-two-batches-rename-onto-one-new-id": (
        lambda: [_rename("R001", A, [X]), dict(_rename("R002", B, [X]), batch=3)],
        [*_without(BASE, A), X], [*_without(BASE, A, B), X, X], 3, set()),
    # R5-3: a delete row with renamed_to keeps the count, as a rename row does. Only consolidate merges.
    "R5-3-a-delete-with-renamed-to-of-two-a-to-one-x": (
        lambda: [applied("R001", A, kind="shape", keeper=None, renamed_to=[X])], [*BASE, A], [*_without(BASE, A), X],
        1, {("R001", _count_line(2, A, X, 1))}),
    "R5-3-a-delete-with-renamed-to-of-two-a-to-two-x": (
        lambda: [applied("R001", A, kind="shape", keeper=None, renamed_to=[X])], [*BASE, A],
        [*_without(BASE, A), X, X], 1, set()),
    "T2-two-speed-rows-merge-into-one-test": (
        lambda: [_rename("R001", A, [X], "speed"), _rename("R002", B, [X], "speed")],
        BASE, [*_without(BASE, A, B), X], 1, {("R001", static_merge_line(X)), ("R002", static_merge_line(X))}),
    # The implementer's readings (labelled in the report; the lead rules). Each fails closed.
    # Reading 2: a cut and a restore of one ID in one batch.
    "reading2-a-cut-and-a-restore-of-one-id": (
        lambda: [_restore("R001", A), applied("R002", A, kind="shape", keeper=None, batch=2)], BASE, BASE, 2,
        {("R001", f"the row restores the test {A}, and a row of batch 2 cuts it: a batch cuts a test or restores "
                  "it, not both")}),
    # Reading 3: two restore rows of one ID need one added test each.
    "reading3-two-restores-with-one-added-test": (
        lambda: [_restore("R001", A), _restore("R002", A)], _without(BASE, A), BASE, 2,
        {(key, f"the row restores the test {A}, and batch 2 added 1 test of that ID that no other row claims, for "
               "2 restore rows: each restored test must be added in batch 2") for key in ("R001", "R002")}),
    # Reading 4: a rename row whose old ID lost no test.
    "reading4-a-rename-whose-old-id-lost-nothing": (
        lambda: [_rename("R001", A, [X])], BASE, [*BASE, X], 1,
        {("R001", f"the row renames the test {A}, and no test of that ID is gone in batch 1"),
         (None, f"the test {X} is new after batch 1, and the rows of batch 1 give that ID 0: 1 more test has no row")}),
    # Reading 5: a merge that the static rule refuses gives no second line from the count.
    "reading5-a-retain-and-a-consolidate-onto-one-new-id": (
        lambda: [_rename("R001", A, [X]), _consolidate("R002", B, X)], BASE, [*_without(BASE, A, B), X], 1,
        {("R001", static_merge_line(X))}),
    "swap-a-rename-cycle-uses-the-count-before": (
        lambda: [_rename("R001", A, [B]), _rename("R002", B, [A])], BASE, BASE, 1, set()),
    # The split-chain reading (accepted): a new ID of a split that the batch renames away again is no final ID.
    "split-through-a-chain": (
        lambda: [_rename("R001", A, [X]), _rename("R002", A, [Y]), _rename("R003", X, [Z])], [*BASE, A],
        [*_without(BASE, A), Y, Z], 1, {("R001", _chain_line(X, A))}),
    # R5-5: one line, the true cause, on the split row; no other row or ID of the chain gets a line.
    "R5-5-a-split-through-a-longer-chain": (
        lambda: [_rename("R001", A, [X]), _rename("R002", A, [Y]), _rename("R003", X, [Z]), _rename("R004", Z, [W])],
        [*BASE, A], [*_without(BASE, A), Y, W], 1, {("R001", _chain_line(X, A))}),
    # The advisor's probe of 2abe1564: a chain back to the old ID of the split made the split row quiet too, so its
    # cause line was dropped and the batch passed. The cause line now never goes quiet.
    "R5-5-a-chain-back-to-the-old-id-of-the-split": (
        lambda: [_rename("R001", A, [X]), _rename("R002", A, [Y]), _rename("R003", X, [A])], [*BASE, A],
        _without(BASE, A), 1, {("R001", _chain_line(X, A))}),
    "R5-5-a-delete-and-a-chain-back-to-the-old-id": (
        lambda: [applied("R001", A, kind="shape", keeper=None), _rename("R002", A, [X]), _rename("R003", X, [A])],
        [*BASE, A], _without(BASE, A), 1, {("R002", _chain_line(X, A))}),
    "R5-5-a-delete-of-a-test-that-was-not-there": (
        lambda: [applied("R001", Z, kind="shape", keeper=None)], BASE, BASE, 1,
        {("R001", f"the row cuts the test {Z}, and it is not a test before batch 1")}),
    "chain-a-to-b-to-c": (
        lambda: [_rename("R001", A, [B]), _rename("R002", B, [C])], BASE, [*_without(BASE, A), C], 1, set()),
    "chain-a-rename-onto-an-id-that-a-rename-gives-away": (
        lambda: [_rename("R001", A, [C]), _rename("R002", B, [A])], BASE, [*_without(BASE, B), C], 1, set()),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_id_rules_explain_each_removal_and_each_arrival_exactly(name):
    rows, before, after, batch, expected = CASES[name]
    problems = rules(make_ledger(None, rows()), before, after, batch)
    assert {(problem.row, problem.text) for problem in problems} == expected
