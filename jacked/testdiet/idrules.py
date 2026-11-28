"""The rules of the test IDs of one batch: the rows that count, the removals, the additions and the renames.

``jacked.testdiet.reconcile`` calls ``id_problems`` with the two sides of
a batch. The rules:

- Only a row with the status applied and a batch up to N counts. A proposed
  row counts as no row, so its test must still be on the after side. A
  planned row of a later batch is not a problem.
- Each test that the batch removed needs a counted delete or consolidate
  row, or a counted row that renames it. The newest counted row of its ID
  decides, so a delete row of an earlier batch does not explain a removal
  after a restore, or after a later row gave the ID to another test.
- The sides are multisets (ruling 38): a removal or an addition is a change
  of the count of an ID.
- Each test that the batch added is a new ID of a row of batch N, or the
  test of a retain row of batch N that restores it (``restore_reason``).
  The rows of batch N give one test to each new ID (a merge of rows gives
  one test), and each restore row gives one test of its ID (R3-11).
- A merge is a cut (ruling 46): a row that is not consolidate, whose new
  ID more than one test has after the batch, is refused.
  Each new ID of a row of batch N is on the after side, and it is new: not
  a test before the batch, unless a row of the batch renames that test away
  too. The rows of earlier batches are history: a later batch can cut a
  test that they renamed, or restore a test that they deleted.
- The test of a cut or of a rename of batch N is a test before the batch.
  A cut row of batch N whose test is on the after side, with no test of its
  ID removed, is a problem. So is a keeper that is not on the after side
  (or did not pass, when the after side is a run).

No rule here reads git or the history store.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from jacked.testdiet.idset import IdSet, Sides
from jacked.testdiet.ledger_model import CUTS, Problem, has_text
from jacked.testdiet.model import one_line


def counted_rows(rows: Sequence[tuple[str, Mapping]], batch: int) -> list[tuple[str, Mapping]]:
    """The rows that count for batch ``batch``: the status applied, and a batch from 1 to ``batch``."""
    return [(label, row) for label, row in rows
            if row["status"] == "applied" and isinstance(row.get("batch"), int) and row["batch"] <= batch]


def id_problems(sides: Sides, rows: Sequence[tuple[str, Mapping]], batch: int) -> list[Problem]:
    """The rules of the test IDs, on the valid rows ``rows`` (``Check.rows``). No git, no store.

    The sides are multisets (ruling 38): a removal or an addition is a change
    of the count of an ID, so one test of two with one title counts too.
    """
    before, after = sides.before.ids, sides.after.ids
    removed, added = before - after, after - before
    counted = counted_rows(rows, batch)
    current = [(label, row) for label, row in counted if row["batch"] == batch]
    problems: list[Problem] = []
    newest = _newest_rows(counted)
    arrived = _newest_arrivals(counted)
    for test_id in sorted(removed):
        rows_of = newest.get(test_id)
        came = arrived.get(test_id)
        if rows_of is not None and came is not None and came >= rows_of[0]["batch"]:
            problems.append(Problem(None, f"{_gone(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and a row of batch {came} gave it as a new ID after its newest applied "
                                          f"row (batch {rows_of[0]['batch']}): it needs a new delete, consolidate or "
                                          "rename row"))
        elif rows_of is None:
            problems.append(Problem(None, f"{_gone(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and no applied delete, consolidate or rename row of batch {batch} or "
                                          "before names it"))
        elif not all(row["mark"] in CUTS or _renames_away(row) for row in rows_of):
            problems.append(Problem(None, f"{_gone(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and its newest applied row (batch {rows_of[0]['batch']}) does not cut "
                                          "it or give it a new ID"))
    # R3-11: the rows give a count of tests to each ID: one for a new ID (a merge gives one test), one per restore.
    gives = Counter({new: 1 for _, row in current for new in row.get("renamed_to") or [] if new != row["id"]})
    gives.update(row["id"] for _, row in current if _restores(row))
    for test_id in sorted(added):
        if not gives[test_id]:
            problems.append(Problem(None, f"{_new(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and no applied row of batch {batch} names it in renamed_to or restores "
                                          "it"))
        elif added[test_id] > gives[test_id]:
            extra = added[test_id] - gives[test_id]
            problems.append(Problem(None, f"{_new(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and the rows of batch {batch} give that ID {gives[test_id]}: {extra} "
                                          f"more {'test has' if extra == 1 else 'tests have'} no row"))
    renames = [row for _, row in current if row.get("renamed_to")]
    context = _Batch(number=batch, before=before, after=after, removed=removed,
                     # A row renames its test away only when it names other IDs: X -> [X] renames nothing.
                     departures=Counter(row["id"] for row in renames if _renames_away(row)))
    # Two rows that give one new ID are a merge: the static rule of ledger verify (ledger_rows._renames), which ids
    # runs (R2-3), refuses each such row that is not consolidate (ruling 46). Two consolidate rows can merge (R2-2).
    for label, row in current:
        problems += _row_of_the_batch(label, row, context)
    for label, row in counted:
        problems += _keeper_problems(label, row, sides.after, batch)
    for label, row in rows:
        if row["status"] == "proposed" and row["id"] not in after:
            problems.append(Problem(label, f"the row is proposed, so its test {one_line(row['id'])} must stay, "
                                           f"and it is not in the tests after batch {batch}"))
    return problems


#: The verb of a cut row in its problem line.
_CUT_VERBS = {"delete": "deletes", "consolidate": "consolidates"}


@dataclass(frozen=True)
class _Batch:
    """The sides of batch ``number`` as counts, read one time for the rules of each of its rows."""

    number: int
    before: Counter
    after: Counter
    removed: Counter
    #: The tests of each ID that a row of the batch renames away to other IDs.
    departures: Counter


def _row_of_the_batch(label: str, row: Mapping, context: _Batch) -> list[Problem]:
    """The rules of one counted row of batch N: its own test, its new IDs, its restore and its cut.

    The test of a cut or of a rename must be a test before the batch (spec
    M1). A new ID of ``renamed_to`` must be new: not a test before the
    batch, unless rows of the batch rename each test of that ID away too (a
    chain of renames, spec F2). A row cannot name its own test in
    ``renamed_to``. A cut row whose test is still there, with no test of
    its ID removed, is a problem; the rows of earlier batches are history
    (ruling 38: one test of two with one ID can stay).
    """
    before, after, batch = context.before, context.after, context.number
    test_id, problems = row["id"], []
    renames = bool(row.get("renamed_to"))
    if (row["mark"] in CUTS or renames) and test_id not in before:
        verb = "cuts" if row["mark"] in CUTS else "renames"
        problems.append(Problem(label, f"the row {verb} the test {one_line(test_id)}, and it is not a test before "
                                       f"batch {batch}"))
    if test_id in (row.get("renamed_to") or []):
        problems.append(Problem(label, f"the row names its own test {one_line(test_id)} in renamed_to: a rename "
                                       "gives a test a new ID"))
    for new in row.get("renamed_to") or []:
        if new == test_id:
            continue
        if new not in after:
            problems.append(Problem(label, f"the new ID {one_line(new)} of renamed_to is not in the tests after "
                                           f"batch {batch}"))
        if before[new] > context.departures[new]:
            problems.append(Problem(label, f"the new ID {one_line(new)} of renamed_to was already a test before "
                                           f"batch {batch}: a rename gives a test a new ID"))
        if row["mark"] != "consolidate" and after[new] > 1:
            problems.append(Problem(label, f"the row is a part of a merge: {after[new]} tests have its new ID "
                                           f"{one_line(new)} after batch {batch}, and a merge is a cut, so only "
                                           "a consolidate row can merge tests"))
    if _restores(row) and test_id not in after:
        problems.append(Problem(label, f"the row restores the test {one_line(test_id)}, and it is not in the tests "
                                       f"after batch {batch}"))
    if row["mark"] in CUTS and test_id in after and not context.removed[test_id]:
        problems.append(Problem(label, f"the row {_CUT_VERBS[row['mark']]} the test {one_line(test_id)}, and the "
                                       f"test is still in the tests after batch {batch}"))
    return problems


def _gone(test_id: str, before: int, after: int) -> str:
    """The start of the line of a removal: one test, every test of an ID, or some of them.

    >>> _gone("a", 1, 0), _gone("a", 2, 1), _gone("a", 3, 0)
    ('the test a is gone', '1 of the 2 tests with the ID a is gone', 'the 3 tests with the ID a are gone')
    """
    name, gone = one_line(test_id), before - after
    if before == 1:
        return f"the test {name} is gone"
    if after == 0:
        return f"the {before} tests with the ID {name} are gone"
    return f"{gone} of the {before} tests with the ID {name} {'is' if gone == 1 else 'are'} gone"


def _new(test_id: str, before: int, after: int) -> str:
    """The start of the line of an addition: a new test, new tests of one ID, or more tests of an ID.

    >>> _new("a", 0, 1), _new("a", 0, 2), _new("a", 1, 2)
    ('the test a is new', '2 tests with the ID a are new', '1 more test has the ID a')
    """
    name, more = one_line(test_id), after - before
    if before == 0:
        return f"the test {name} is new" if after == 1 else f"{after} tests with the ID {name} are new"
    return f"{more} more test{'' if more == 1 else 's'} {'has' if more == 1 else 'have'} the ID {name}"


def _newest_rows(counted: Sequence[tuple[str, Mapping]]) -> dict[str, list[Mapping]]:
    """The counted rows of each test ID that have its newest batch: they decide what a removal means.

    A delete row of batch 1 does not explain a removal after a restore of
    batch 2. A delete row of batch 1 does explain the removal of the second
    test of two with one ID in batch 2 (ruling 38), because it is still the
    newest row of that ID.
    """
    found: dict[str, list[Mapping]] = {}
    for _, row in counted:
        rows = found.setdefault(row["id"], [])
        if rows and rows[0]["batch"] < row["batch"]:
            rows.clear()
        if not rows or rows[0]["batch"] == row["batch"]:
            rows.append(row)
    return found


def _newest_arrivals(counted: Sequence[tuple[str, Mapping]]) -> dict[str, int]:
    """The newest batch in which a counted row gave each ID as a new ID (``renamed_to``, a self-rename left out).

    An ID that came back that way is a new test: the older rows of the ID
    do not explain its removal.
    """
    found: dict[str, int] = {}
    for _, row in counted:
        if _renames_away(row):
            for new in row["renamed_to"]:
                found[new] = max(found.get(new, 0), row["batch"])
    return found


def _renames_away(row: Mapping) -> bool:
    """True when the row gives its test other IDs: a row that names its own test renames nothing."""
    renamed_to = row.get("renamed_to") or []
    return bool(renamed_to) and row["id"] not in renamed_to


def _restores(row: Mapping) -> bool:
    """True for a restore row (rulings 4 and 33): a retain row with the reason of the restore."""
    return row["mark"] == "retain" and has_text(row.get("restore_reason"))


def _keeper_problems(label: str, row: Mapping, after: IdSet, batch: int) -> list[Problem]:
    keeper = row.get("keeper")
    if not has_text(keeper):
        return []
    if keeper not in after.ids:
        return [Problem(label, f"the keeper {one_line(keeper)} is not in the tests after batch {batch}")]
    state = None if after.states is None else after.states.get(keeper)
    if after.states is not None and state != "passed":
        return [Problem(label, f"the keeper {one_line(keeper)} is {one_line(state) or 'not recorded'} in the "
                               "after run; a keeper must pass")]
    return []
