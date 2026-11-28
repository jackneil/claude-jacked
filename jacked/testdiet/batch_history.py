"""The committed rows of a batch (ruling 40).

``jacked tests ids`` checks batch N on its committed rows: the rows of the
ledger file must be the rows of the ledger in the tree of ``--after``
(``committed_problems``). Rows compare by ``row_claims``: ``row_digest``
and the status, batch and restore_reason, the fields that the ID rules
read, so an edit of an evidence field passes.

The earlier batches are checked against their check records
(``checkrecord.history_problems``, ruling 45), not against the ledger of
an after tree: a commit can hold a forged ledger, and a real collect of
that commit gives a valid ref.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from jacked.testdiet import tree
from jacked.testdiet.ledger import parse_ledger
from jacked.testdiet.ledger_model import LedgerError, Problem, row_digest
from jacked.testdiet.model import error_text

#: The name of the ledger file in its run folder.
LEDGER_NAME = "ledger.json"


def ledger_blob(top: Path, tree_ish: str, path: str) -> bytes | None:
    """The bytes of the file ``path`` (from the top) in ``tree_ish`` (a tree, a commit or HEAD), or None."""
    code, out = tree.git(Path(top), "cat-file", "blob", f"{tree_ish}:{path}")
    return out if code == 0 else None


def ledger_at(top: Path, tree_hash: str, folder: str) -> tuple[Mapping | None, str | None]:
    """The ledger in the run folder ``folder`` of the tree ``tree_hash``, or None and the reason."""
    out = ledger_blob(top, tree_hash, f"{folder}/{LEDGER_NAME}")
    if out is None:
        return None, "holds no ledger.json in the run folder"
    try:
        return parse_ledger(out), None
    except LedgerError as exc:
        return None, f"holds a ledger that cannot be read ({error_text(exc)})"


def row_claims(ledger: Mapping) -> list[tuple[str, str]]:
    """Each row as (``row_digest``, its status, batch and restore_reason), sorted.

    A ledger that differs on a field that the ID rules read differs here.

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
