"""The committed rows of a batch (ruling 40), and the rows of each earlier batch as history (ruling 53).

``jacked tests ids`` checks batch N on its committed rows: the rows of the
ledger file must be the rows of the ledger in the tree of ``--after``
(``committed_problems``). So the ledger in the after tree of batch k holds
the rows that ``ids`` checked for batch k.

``history_problems`` reads that ledger for each batch k: ``ids`` for each
earlier batch, ``ledger verify`` for each batch, the last one too. The
applied rows of batch k now must be the applied rows of batch k in the
ledger of its after tree. So a row that a later commit adds to batch k,
edits or removes is a problem, and a row with an earlier batch number
cannot explain a removal of a later batch. The one change that the history
allows is the restore of ruling 4 (ruling 47): a cut row of batch k becomes
a retain row, applied, of a later batch M, with a restore_reason. The ID
rules of batch M check that its test is back.

Rows compare by ``claim_of``: ``row_digest`` and the status, batch and
restore_reason, the fields that the ID rules read, so an edit of an
evidence field passes. The check reads only git: the trees of the batch
entries and the ledger blobs in them. So it gives one result in each clone
that holds the history of the branch. It defends against an honest mistake
with the rows of a batch, not against a ledger that is edited on purpose
(the owner's threat model, ruling 53).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from jacked.testdiet import tree, treefiles
from jacked.testdiet.ledger_json import parse_ledger
from jacked.testdiet.ledger_model import CUTS, LedgerError, Problem, has_text, row_digest
from jacked.testdiet.model import error_text, one_line

#: The name of the ledger file in its run folder.
LEDGER_NAME = "ledger.json"


def ledger_at(top: Path, tree_hash: str, folder: str) -> tuple[Mapping | None, str | None]:
    """The ledger in the run folder ``folder`` of the tree ``tree_hash``, or None and the reason."""
    out = treefiles.blob_at(top, tree_hash, f"{folder}/{LEDGER_NAME}")
    if out is None:
        if tree.rev(Path(top), f"{tree_hash}^{{tree}}") is None:
            return None, treefiles.NOT_IN_CLONE
        return None, "holds no ledger.json in the run folder"
    try:
        return parse_ledger(out), None
    except LedgerError as exc:
        return None, f"holds a ledger that cannot be read ({error_text(exc)})"


def claim_of(row: Mapping) -> tuple[str, str]:
    """The claim of a row: ``row_digest``, and its status, batch and restore_reason, the fields that ``ids`` reads.

    >>> claim_of({"id": "t", "mark": "delete", "status": "applied", "batch": 1})[1]
    '["applied", 1, null]'
    """
    rest = [row.get("status"), row.get("batch"), row.get("restore_reason")]
    return row_digest(row), json.dumps(rest, sort_keys=True)


def row_claims(ledger: Mapping) -> list[tuple[str, str]]:
    """The claim of each row (``claim_of``), sorted. A ledger that differs on a field that the ID rules read differs here.

    >>> row_claims({"rows": "x"})
    [('', '"x"')]
    """
    rows = ledger.get("rows")
    if not isinstance(rows, list):
        return [("", json.dumps(rows, sort_keys=True))]
    return sorted(claim_of(row) if isinstance(row, Mapping) else ("", json.dumps(row, sort_keys=True))
                  for row in rows)


def committed_problems(ledger: Mapping, top: Path, folder: str, after_tree: str) -> list[Problem]:
    """Ruling 40: the rows of ``ledger`` (the file) are the rows of the ledger in the tree of --after."""
    committed, reason = ledger_at(top, after_tree, folder)
    if committed is None:
        if reason.startswith("holds no"):
            return [Problem(None, "the tree of --after holds no ledger.json in the run folder: commit the ledger "
                                  "with the edits of the batch, then collect the after side")]
        return [Problem(None, f"the ledger in the tree of --after cannot be read ({reason})")]
    if row_claims(committed) != row_claims(ledger):
        return [Problem(None, "the rows of the ledger are not the rows of the ledger in the tree of --after: ids "
                              "checks the committed batch, so commit the rows with the edits of the batch and "
                              "collect the after side again")]
    return []


def batch_rows(ledger: Mapping, batch: int) -> dict[str, Mapping]:
    """The applied rows of batch ``batch`` of ``ledger``, by key. A row with no text key is left out.

    The static rules of ``ledger verify`` refuse such a row, so no batch counts it.

    >>> sorted(batch_rows({"rows": [{"key": "R1", "status": "applied", "batch": 1}, {"key": "R2"}]}, 1))
    ['R1']
    """
    rows = ledger.get("rows")
    found: dict[str, Mapping] = {}
    for row in rows if isinstance(rows, list) else []:
        if (isinstance(row, Mapping) and isinstance(row.get("key"), str) and row.get("status") == "applied"
                and row.get("batch") == batch):
            found[row["key"]] = row
    return found


def history_problems(ledger: Mapping, entries: Mapping[int, Mapping], read_place: tuple[Path, str],
                     upto: int) -> list[Problem]:
    """Each batch of ``entries`` against the ledger of its after tree. ``read_place`` is (the top, the run folder).

    ``upto`` is the newest batch that a restore row can have: N for
    ``ids --batch N``, the last batch for ``ledger verify``.
    """
    top, folder = read_place
    problems: list[Problem] = []
    for number in sorted(entries):
        committed, reason = ledger_at(Path(top), entries[number]["after"], folder)
        if committed is None:
            # A tree that the clone does not hold names the cause and the fix; else ids could not read the rows.
            tail = "" if reason == treefiles.NOT_IN_CLONE else (", so ids and ledger verify cannot read the rows that "
                                                                 "ids checked for that batch")
            problems.append(Problem(None, f"batch {number}: the after tree of its entry {reason}{tail}"))
            continue
        problems += batch_problems((number, upto), committed, ledger)
    return problems


def batch_problems(batches: tuple[int, int], committed: Mapping, ledger: Mapping) -> list[Problem]:
    """The line of batch ``batches[0]`` when its applied rows in ``committed`` are not its rows in ``ledger``. No git.

    ``committed`` is the ledger of the after tree of the batch, and
    ``batches[1]`` is the newest batch that a restore row can have
    (``history_problems``). An empty list means that the rows agree.
    """
    number = batches[0]
    changes = _row_changes(batches, committed, ledger)
    if not changes:
        return []
    return [Problem(None, f"batch {number}: its applied rows are not the rows of batch {number} in the ledger of its "
                          f"after tree ({len(changes)} {'change' if len(changes) == 1 else 'changes'}, such as "
                          f"{changes[0]}): the rows of a batch are history, and only the restore of a cut test can "
                          "change one")]


def _row_changes(batches: tuple[int, int], then_ledger: Mapping, now_ledger: Mapping) -> list[str]:
    """Each difference between the applied rows of batch ``batches[0]`` then and now, as a short text."""
    number = batches[0]
    now, then = batch_rows(now_ledger, number), batch_rows(then_ledger, number)
    changes = []
    for key in sorted(set(now) | set(then)):
        if key not in then:
            changes.append(f"the row {one_line(key)} is new")
        elif key not in now:
            if not _restored(then[key], now_ledger, batches):
                changes.append(f"the row {one_line(key)} is gone")
        elif claim_of(now[key]) != claim_of(then[key]):
            changes.append(f"the row {one_line(key)} changed")
    return changes


def _restored(then: Mapping, ledger: Mapping, batches: tuple[int, int]) -> bool:
    """Ruling 47: a cut row of batch k is now a retain row, applied, of a batch M (k < M <= upto), with its reason.

    The row keeps its key and its test. The ID rules of batch M check that
    the test is back, and the ledger of the after tree of M holds the row.
    """
    batch, upto = batches
    rows = ledger.get("rows")
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, Mapping) and row.get("key") == then.get("key"):
            later = row.get("batch")
            return (then.get("mark") in CUTS and row.get("mark") == "retain" and row.get("status") == "applied"
                    and isinstance(later, int) and not isinstance(later, bool) and batch < later <= upto
                    and has_text(row.get("restore_reason")) and row.get("id") == then.get("id"))
    return False
