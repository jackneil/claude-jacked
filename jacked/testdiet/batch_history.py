"""The committed rows of a batch, and the earlier batches of a ledger as history (ruling 40, R2-1).

``jacked tests ids`` checks batch N on its committed rows: the rows of the
ledger file must be the rows of the ledger in the tree of ``--after``
(``committed_problems``). At batch N it also checks each earlier batch k
(``history_problems``):

- The trees of the entry of batch k are the trees of the store records of
  its refs (``before_ref`` and ``after_ref``). The chain check reads trees
  modulo the run files, so an after tree with another ledger passes it;
  this tie does not.
- The applied rows of batch k are the applied rows of batch k in the ledger
  of its after tree: the rows that ``ids`` checked at batch k. So a later
  commit cannot add, edit or remove one, and a row with an earlier batch
  number cannot explain a removal at batch N.

Rows compare by ``row_claims``: ``row_digest`` and the status, batch and
restore_reason, the fields that the ID rules read. An edit of an evidence
field of an old row passes. The limit: the store is a folder of this clone,
so a forged store record defeats the tie of the refs.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from jacked.testdiet import history, store, tree
from jacked.testdiet.ledger import parse_batches, parse_ledger
from jacked.testdiet.ledger_model import LedgerError, LedgerPlace, Problem, row_digest
from jacked.testdiet.model import RunMeta, error_text, one_line

#: The name of the ledger file in its run folder.
LEDGER_NAME = "ledger.json"


def ledger_at(top: Path, tree_hash: str, folder: str) -> tuple[Mapping | None, str | None]:
    """The ledger in the run folder ``folder`` of the tree ``tree_hash``, or None and the reason."""
    code, out = tree.git(Path(top), "cat-file", "blob", f"{tree_hash}:{folder}/{LEDGER_NAME}")
    if code != 0:
        return None, "holds no ledger.json in the run folder"
    try:
        return parse_ledger(out), None
    except LedgerError as exc:
        return None, f"holds a ledger that cannot be read ({error_text(exc)})"


def row_claims(ledger: Mapping, batch: int | None = None) -> list[tuple[str, str]]:
    """Each row as (``row_digest``, its status, batch and restore_reason), sorted.

    With ``batch``, only the applied rows of that batch. A ledger that
    differs on a field that the ID rules read differs here.

    >>> row_claims({"rows": "x"})
    [('', '"x"')]
    """
    rows = ledger.get("rows")
    if not isinstance(rows, list):
        return [("", json.dumps(rows, sort_keys=True))]
    claims = []
    for row in rows:
        if not isinstance(row, Mapping):
            claims.append(("", json.dumps(row, sort_keys=True)))
            continue
        if batch is not None and not (row.get("status") == "applied" and row.get("batch") == batch):
            continue
        rest = [row.get("status"), row.get("batch"), row.get("restore_reason")]
        claims.append((row_digest(row), json.dumps(rest, sort_keys=True)))
    return sorted(claims)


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


def history_problems(ledger: Mapping, place: LedgerPlace, folder: str, runs: Sequence[RunMeta]) -> list[Problem]:
    """R2-1: each earlier batch (each entry of ``ledger``) is history; see the module docstring.

    ``runs`` is the one read of the store. The entries are read with
    ``parse_batches``; an entry that it leaves out has its own line.
    """
    raw = ledger.get("batches")
    entries, _ = parse_batches(raw if isinstance(raw, Mapping) else {})
    problems: list[Problem] = []
    for number in sorted(entries):
        entry = entries[number]
        for side in ("before", "after"):
            ref = entry[f"{side}_ref"]
            found = _ref_tree(Path(place.store), runs, ref)
            if found is None:
                problems.append(Problem(None, f"batch {number}: its {side}_ref {one_line(ref)} is not a collection "
                                              f"or a run in the history of this clone, so ids cannot prove the "
                                              f"{side} tree of batch {number}"))
            elif found != entry[side]:
                problems.append(Problem(None, f"batch {number}: the {side} tree of its entry is not the tree of its "
                                              f"{side}_ref {one_line(ref)}: the entry of an earlier batch is history"))
        committed, reason = ledger_at(Path(place.top), entry["after"], folder)
        if committed is None:
            problems.append(Problem(None, f"the after tree of batch {number} {reason}"))
        elif row_claims(committed, number) != row_claims(ledger, number):
            problems.append(Problem(None, f"the applied rows of batch {number} are not the rows of batch {number} in "
                                          "the ledger of its after tree: the rows of an earlier batch are history, "
                                          "so a later commit cannot add, edit or remove one"))
    return problems


def _ref_tree(store_path: Path, runs: Sequence[RunMeta], ref: str) -> str | None:
    """The tree of the collection or the run ``ref`` of the store, or None when the store holds neither."""
    if not history.is_run_id(ref):
        return None
    try:
        found = store.read_collection(store_path, ref)
    except (history.DamagedRecordError, OSError):
        found = None
    if found is not None:
        return found.tree.tree
    meta = store.run_meta(runs, ref)
    return None if meta is None else meta.tree.tree
