"""The history check of each batch (``jacked.testdiet.batch_history.history_problems``, rulings 47 and 53).

The CLI tests (``test_testdiet_collect_history.py``, ``test_testdiet_clone_verify.py``)
drive real batches. These tests pin each clause of the restore rule one at a
time: each case changes one fact of a valid restore, and only that fact. The
rule (``batch_history.batch_problems``) gets the two ledgers in memory, with
no process; the read of the ledger of an after tree from git has its own
tests at the end, on real trees.
"""

from __future__ import annotations

import copy
import json

import pytest

from jacked.testdiet import batch_history, treefiles
from tests._testdiet import git, hermetic_git, make_repo
from tests._testdiet_rules import no_processes

FOLDER = "docs/test-diet/run-1"
BEFORE = "b" * 40
SHAPE = "tests/test_shape.py::test_shape"
GONE = ("batch {n}: its applied rows are not the rows of batch {n} in the ledger of its after tree (1 change, such "
        "as the row R001 is gone): the rows of a batch are history, and only the restore of a cut test can change "
        "one")


def _ledger(**row) -> dict:
    """A ledger with the one cut row R001 of batch 2 (applied)."""
    cut = {"key": "R001", "id": SHAPE, "mark": "delete", "kind": "shape", "status": "applied", "batch": 2}
    return {"rows": [{**cut, **row}]}


@pytest.fixture
def top(tmp_path, monkeypatch):
    hermetic_git(tmp_path, monkeypatch)
    return make_repo(tmp_path / "repo")


def _after_tree(top, data: bytes | None) -> str:
    """Commit ``data`` as the ledger of the run folder (no ledger for None) and return the tree of the commit."""
    path = top / FOLDER / "ledger.json"
    if data is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        (top / FOLDER / "report.html").write_bytes(b"<p>r</p>\n")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    git(top, "add", "-A")
    git(top, "commit", "-q", "--allow-empty", "-m", "the after tree of batch 2")
    return git(top, "rev-parse", "HEAD^{tree}")


@pytest.fixture
def data(monkeypatch):
    """A rule test: each process start fails."""
    no_processes(monkeypatch)


def _problems(then: dict, now: dict, upto: int) -> list[str]:
    """The lines of batch 2 whose after tree holds the ledger ``then``, with the ledger ``now`` (in memory)."""
    return [p.text for p in batch_history.batch_problems((2, upto), copy.deepcopy(then), now)]


def test_history_problems_reads_the_ledger_of_the_after_tree_from_git(top):
    # The flow on a real tree: the ledger of the after tree is a blob of a real commit.
    after = _after_tree(top, json.dumps(_ledger()).encode())
    entries = {2: {"before": BEFORE, "after": after}}
    assert batch_history.history_problems(_ledger(**RESTORE), entries, (top, FOLDER), 3) == []
    found = batch_history.history_problems(_ledger(**{**RESTORE, "restore_reason": None}), entries, (top, FOLDER), 3)
    assert [p.text for p in found] == [GONE.format(n=2)]


#: The restore of ruling 4: the cut row R001 of batch 2 is a retain row, applied, of batch 3, with its reason.
RESTORE = {"mark": "retain", "kind": None, "status": "applied", "batch": 3,
           "restore_reason": "the shape test guards the parser after all"}


def test_the_restore_is_the_one_change_that_the_history_allows(data):
    assert _problems(_ledger(), _ledger(**RESTORE), upto=3) == []
    assert _problems(_ledger(), _ledger(), upto=3) == []  # no change at all


@pytest.mark.parametrize("change,upto", [
    ({"restore_reason": None}, 3),             # no reason
    ({"restore_reason": "  "}, 3),             # a reason of white space only
    ({"mark": "fix"}, 3),                      # not a retain row
    ({"status": "proposed"}, 3),               # not applied
    ({"id": "tests/test_shape.py::test_other"}, 3),  # another test
    ({"batch": 4}, 3),                         # a batch after the newest that the check may see
    ({"batch": 1}, 3),                         # a batch before the batch of the cut
    ({"batch": "3"}, 3),                       # a batch that is not a number
    ({"batch": True}, 3),                      # a bool is not a batch number
])
def test_a_change_that_is_not_exactly_the_restore_is_refused(data, change, upto):
    assert _problems(_ledger(), _ledger(**{**RESTORE, **change}), upto) == [GONE.format(n=2)]


def test_only_a_cut_row_can_be_restored(data):
    # A retain row of batch 2 that moves to batch 3 was never a cut, so it restores nothing: its batch changed.
    retained = {"mark": "retain", "kind": None}
    assert _problems(_ledger(**retained), _ledger(**{**RESTORE, "restore_reason": "moved"}), upto=3) == [
        GONE.format(n=2)]


@pytest.mark.parametrize("change,such", [
    ("new", "the row R002 is new"),
    ("changed", "the row R001 changed"),
    ("evidence", None),
])
def test_a_row_that_is_new_or_changed_in_a_batch_is_refused_and_an_evidence_edit_passes(data, change, such):
    now = _ledger()
    if change == "new":
        now["rows"].append({"key": "R002", "id": "tests/test_x.py::test_x", "mark": "delete", "kind": "shape",
                            "status": "applied", "batch": 2})
    elif change == "changed":
        now["rows"][0]["id"] = "tests/test_shape.py::test_other"
    else:
        now["rows"][0]["detects"] = "a better text for the evidence"
    found = _problems(_ledger(), now, upto=2)
    if such is None:
        assert found == []
    else:
        assert found == [GONE.format(n=2).replace("the row R001 is gone", such)]


CANNOT_READ = ", so ids and ledger verify cannot read the rows that ids checked for that batch"


@pytest.mark.parametrize("damage,reason", [
    # A tree that the clone does not hold names the cause and the fix (a shallow clone, a squash).
    ("no-tree", treefiles.NOT_IN_CLONE),
    ("no-ledger", "holds no ledger.json in the run folder" + CANNOT_READ),
    ("bad-ledger", "holds a ledger that cannot be read (LedgerError: the ledger is not a JSON object)" + CANNOT_READ),
])
def test_an_after_tree_that_holds_no_readable_ledger_gives_one_line(top, damage, reason):
    # The check fails closed: a batch whose history git cannot show is a problem, never a pass.
    if damage == "no-tree":
        after = "c" * 40
    else:
        after = _after_tree(top, None if damage == "no-ledger" else b"[1]\n")
    found = batch_history.history_problems(_ledger(), {2: {"before": BEFORE, "after": after}}, (top, FOLDER), 2)
    assert [p.text for p in found] == [f"batch 2: the after tree of its entry {reason}"]


@pytest.mark.parametrize("change,such", [
    ("added-cut", "the row R009 is new"),
    ("flipped-proposed", "the row R003 is new"),
    ("edited-cut", "the row R001 changed"),
    ("removed", "the row R001 is gone"),
])
def test_each_row_change_of_a_later_commit_gives_the_history_line(data, change, such):
    # The changes of the CLI probes of R2-1 and R3-1 (test_testdiet_collect_history.py keeps two in the flow of ids).
    then = _ledger()
    then["rows"].append({"key": "R003", "id": "tests/test_x.py::test_x", "mark": "delete", "kind": "covered",
                         "status": "proposed", "batch": None})
    now = copy.deepcopy(then)
    if change == "added-cut":
        now["rows"].append({"key": "R009", "id": "tests/test_y.py::test_y", "mark": "delete", "kind": "covered",
                            "status": "applied", "batch": 2})
    elif change == "flipped-proposed":
        now["rows"][1].update(status="applied", batch=2)
    elif change == "edited-cut":
        now["rows"][0]["id"] = "tests/test_calc.py::test_adds"
    else:
        now["rows"] = now["rows"][1:]
    assert _problems(then, now, upto=2) == [GONE.format(n=2).replace("the row R001 is gone", such)]



def test_a_row_of_the_batch_that_is_no_longer_applied_is_gone(data):
    # Only an applied row is a row of the batch: a row that goes back to planned leaves the batch.
    now = _ledger()
    now["rows"][0]["status"] = "planned"
    assert _problems(_ledger(), now, upto=2) == [GONE.format(n=2)]


def test_the_claim_of_a_row_holds_its_status(data):
    # ids compares the rows of the ledger with the rows of the after tree by their claims (ruling 40): a proposed row
    # that the file applies is not the committed row.
    applied = _ledger()
    proposed = _ledger(status="proposed")
    assert batch_history.row_claims(applied) != batch_history.row_claims(proposed)
