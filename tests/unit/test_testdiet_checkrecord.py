"""The check record of a batch and its history check (``jacked.testdiet.checkrecord``, rulings 45 and 47).

The CLI tests (``test_testdiet_collect.py``) drive real batches. These
tests pin each clause of the restore rule and of the record filter one at a
time: each case changes one fact of a valid restore, and only that fact.
"""

from __future__ import annotations

import copy

import pytest

from jacked.testdiet import checkrecord

FOLDER = "docs/test-diet/run-1"
BASE = "a" * 40
BEFORE, AFTER = "b" * 40, "c" * 40
SHAPE = "tests/test_shape.py::test_shape"
NO_RECORD = ("batch {n} has no check record in the history store of this clone: jacked tests ids writes one when it "
             "passes a batch, so a batch that it did not pass in this clone is not checked")
OTHER_CLONE = ("the history store of this clone holds no check record of the run docs/test-diet/run-1: jacked tests "
               "ids keeps the check record of each batch in the clone where it ran, so run ledger verify and each "
               "later ids in that clone")
GONE = ("batch {n}: its applied rows are not the rows that ids checked (1 change, such as the row R001 is gone): the "
        "rows of a checked batch are history, and only the restore of a cut test can change one")


def _ledger(**row) -> dict:
    """A ledger with the one cut row R001 of batch 2 (applied), and the fields that ``record_batch`` reads."""
    cut = {"key": "R001", "id": SHAPE, "mark": "delete", "kind": "shape", "status": "applied", "batch": 2}
    return {"base_tree": BASE, "rows": [{**cut, **row}]}


def _store(tmp_path, ledger: dict, *, folder: str = FOLDER, base: str = BASE):
    store = tmp_path / "store"
    value = copy.deepcopy(ledger)
    value["base_tree"] = base
    checkrecord.record_batch(store, (folder, value), 2, (BEFORE, AFTER))
    return store


def _problems(store, ledger: dict, upto: int) -> list[str]:
    entries = {2: {"before": BEFORE, "after": AFTER}}
    return [p.text for p in checkrecord.history_problems(ledger, entries, (store, FOLDER), upto)]


#: The restore of ruling 47: the cut row R001 of batch 2 is a retain row, applied, of batch 3, with its reason.
RESTORE = {"mark": "retain", "kind": None, "status": "applied", "batch": 3,
           "restore_reason": "the shape test guards the parser after all"}


def test_the_restore_of_ruling_47_is_the_one_change_that_a_record_allows(tmp_path):
    store = _store(tmp_path, _ledger())
    assert _problems(store, _ledger(**RESTORE), upto=3) == []
    assert _problems(store, _ledger(), upto=3) == []  # no change at all


@pytest.mark.parametrize("change,upto", [
    ({"restore_reason": None}, 3),             # no reason
    ({"restore_reason": "  "}, 3),             # a reason of white space only
    ({"mark": "fix"}, 3),                      # not a retain row
    ({"status": "proposed"}, 3),               # not applied
    ({"id": "tests/test_shape.py::test_other"}, 3),  # another test
    ({"batch": 4}, 3),                         # a batch after the newest that the check may see
    ({"batch": 1}, 3),                         # a batch before the batch of the record
    ({"batch": "3"}, 3),                       # a batch that is not a number
])
def test_a_change_that_is_not_exactly_the_restore_is_refused(tmp_path, change, upto):
    store = _store(tmp_path, _ledger())
    assert _problems(store, _ledger(**{**RESTORE, **change}), upto) == [GONE.format(n=2)]


def test_only_a_cut_row_can_be_restored(tmp_path):
    # A retain row of batch 2 that moves to batch 3 was never a cut, so it restores nothing: its batch changed.
    retained = {"mark": "retain", "kind": None}
    store = _store(tmp_path, _ledger(**retained))
    assert _problems(store, _ledger(**{**RESTORE, "restore_reason": "moved"}), upto=3) == [GONE.format(n=2)]


@pytest.mark.parametrize("other", ["folder", "base_tree"])
def test_a_record_of_another_ledger_is_no_record(tmp_path, other):
    # The run folder and base_tree name the ledger: a record of another run folder or base tree is not its record.
    # With no record of the run at all, the line is the one line of ruling 50.
    if other == "folder":
        store = _store(tmp_path, _ledger(), folder="docs/test-diet/run-2")
    else:
        store = _store(tmp_path, _ledger(), base="d" * 40)
    assert _problems(store, _ledger(), upto=2) == [OTHER_CLONE]


def test_a_clone_with_no_record_of_the_run_gives_one_line_for_all_its_batches(tmp_path):
    # Ruling 50: another clone (a CI runner, a fresh clone) holds no check record of the run. That is one cause.
    entries = {n: {"before": BEFORE, "after": AFTER} for n in (1, 2, 3)}
    found = checkrecord.history_problems(_ledger(), entries, (tmp_path / "store", FOLDER), 3)
    assert [p.text for p in found] == [OTHER_CLONE]


def test_a_store_with_records_of_the_run_still_names_each_batch_with_no_record(tmp_path):
    # The per-batch line stays when the store holds records of the run, but not the record of one batch.
    store = _store(tmp_path, _ledger())
    entries = {2: {"before": BEFORE, "after": AFTER}, 3: {"before": AFTER, "after": "e" * 40}}
    found = checkrecord.history_problems(_ledger(), entries, (store, FOLDER), 3)
    assert [p.text for p in found] == [NO_RECORD.format(n=3)]


def test_a_checks_folder_that_cannot_be_listed_gives_one_line_and_counts_as_no_record(tmp_path, capsys):
    # The advisor's probe of round 3: an OSError other than FileNotFoundError left ids with a traceback.
    store = tmp_path / "store"
    store.mkdir()
    (store / checkrecord.CHECKS).write_text("not a folder\n", encoding="utf-8")
    assert _problems(store, _ledger(), upto=2) == [OTHER_CLONE]
    err = capsys.readouterr().err
    assert "the check records of the history store cannot be listed" in err, err
    assert err.count("\n") == 1, err
