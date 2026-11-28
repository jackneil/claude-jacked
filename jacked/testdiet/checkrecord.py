"""The check record of a batch, and the history check of each checked batch (rulings 45 and 47).

When ``jacked tests ids`` passes batch N, it writes a check record to the
history store of this clone (``record_batch``). The record holds the run
folder, ``base_tree``, N, the before and after trees, and each applied row
of batch N: its key, its claim (``row_digest`` and the status, batch and
restore_reason), and whether it cuts a test. The ledger and its field
``batches`` can be edited, and a real ``jacked tests collect`` of a commit
with a forged ledger gives a valid ref. A check record is written only by
an ``ids`` that passed, so it is the anchor of the history.

``history_problems`` checks each batch of the field ``batches`` against
its record: ``ids`` for each earlier batch, ``ledger verify`` for each
batch, the last one too. A batch with no record is a problem. The trees of
its entry must be the trees of its record, and its applied rows must be the
rows of its record. The one change that a record allows is the restore of
ruling 4 (ruling 47): a cut row of batch k becomes a retain row, applied,
of a later batch M, with a restore_reason. The ID rules of batch M check
that its test is back; the record of M then holds the row.

The limit: the store is a folder of this clone, so a forged check record
defeats the anchor. ``ledger verify`` in another clone finds no record.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from jacked.atomic_io import atomic_write_bytes
from jacked.regular_file import open_regular_fd
from jacked.testdiet.ledger_model import CUTS, Problem, has_text, is_hex, row_digest
from jacked.testdiet.model import emit, error_text, one_line

logger = logging.getLogger(__name__)

#: The folder of the check records in the history store.
CHECKS = "checks"
#: The version of the form of a check record.
CHECK_SCHEMA = 1
#: Ruling 50: the one line of a clone that holds no check record of the run (another clone, a CI runner).
OTHER_CLONE = ("the history store of this clone holds no check record of the run {folder}: jacked tests ids keeps "
               "the check record of each batch in the clone where it ran, so run ledger verify and each later ids "
               "in that clone")


@dataclass(frozen=True)
class RowClaim:
    """One applied row of a checked batch: its key, its claim, its test, and whether it cuts that test."""

    key: str
    claim: tuple[str, str]
    test_id: str
    cut: bool


@dataclass(frozen=True)
class CheckRecord:
    """What ``ids`` checked for one batch of one ledger (the run folder and ``base_tree`` name the ledger)."""

    folder: str
    base_tree: str
    batch: int
    before: str
    after: str
    rows: tuple[RowClaim, ...]


def claim_of(row: Mapping) -> tuple[str, str]:
    """The claim of a row: ``row_digest`` and its status, batch and restore_reason, the fields that ``ids`` reads.

    >>> claim_of({"id": "t", "mark": "delete", "status": "applied", "batch": 1})[1]
    '["applied", 1, null]'
    """
    rest = [row.get("status"), row.get("batch"), row.get("restore_reason")]
    return row_digest(row), json.dumps(rest, sort_keys=True)


def batch_rows(ledger: Mapping, batch: int) -> dict[str, Mapping]:
    """The applied rows of batch ``batch`` of ``ledger``, by key. A row with no text key is left out.

    The static rules of ``ledger verify`` refuse such a row, so no batch counts it.
    """
    rows = ledger.get("rows")
    found: dict[str, Mapping] = {}
    for row in rows if isinstance(rows, list) else []:
        if (isinstance(row, Mapping) and isinstance(row.get("key"), str) and row.get("status") == "applied"
                and row.get("batch") == batch):
            found[row["key"]] = row
    return found


def record_batch(store: Path, record_place: tuple[str, Mapping], batch: int, trees: tuple[str, str]) -> None:
    """Write the check record of batch ``batch``: ``record_place`` is (the run folder, the ledger).

    ``trees`` is (before, after). The name of the file is the SHA-256 of
    its text, so a second write of one check is the same file. A write
    that fails raises ``OSError``.
    """
    folder, ledger = record_place
    rows = [{"key": key, "claim": list(claim_of(row)), "test_id": row.get("id"), "cut": row.get("mark") in CUTS}
            for key, row in sorted(batch_rows(ledger, batch).items())]
    value = {"schema": CHECK_SCHEMA, "folder": folder, "base_tree": ledger.get("base_tree"), "batch": batch,
             "before": trees[0], "after": trees[1], "rows": rows}
    text = (json.dumps(value, ensure_ascii=True, indent=1, sort_keys=True) + "\n").encode("ascii")
    name = hashlib.sha256(text).hexdigest()
    atomic_write_bytes(Path(store) / CHECKS / f"{name}.json", text, fsync=True)


def read_records(store: Path, folder: str, base_tree: str) -> dict[int, list[CheckRecord]]:
    """The check records of the ledger of ``folder`` and ``base_tree``, by batch.

    A record that cannot be read gives one line, and counts as no record.
    A folder of records that cannot be listed gives one line, and counts as
    no record for each batch, so the check fails closed and never stops.
    """
    path = Path(store) / CHECKS
    try:
        names = sorted(name for name in os.listdir(path) if name.endswith(".json"))
    except FileNotFoundError:
        return {}
    except OSError as exc:
        logger.debug("read_records: the folder %s cannot be listed", path, exc_info=True)
        emit(f"the check records of the history store cannot be listed ({error_text(exc)}), so each batch counts "
             "as a batch with no record.")
        return {}
    found: dict[int, list[CheckRecord]] = {}
    for name in names:
        try:
            record = _parse(_read(path / name))
        except (OSError, ValueError) as exc:
            logger.debug("read_records: %s", name, exc_info=True)
            emit(f"the check record {one_line(name)} cannot be read ({type(exc).__name__}), so it counts as no "
                 "record.")
            continue
        if record.folder == folder and record.base_tree == base_tree:
            found.setdefault(record.batch, []).append(record)
    return found


def _read(path: Path) -> bytes:
    fd = open_regular_fd(path)
    try:
        parts = []
        while chunk := os.read(fd, 1 << 16):
            parts.append(chunk)
        return b"".join(parts)
    finally:
        os.close(fd)


def _parse(data: bytes) -> CheckRecord:
    """A check record from its file. A file of another form raises ``ValueError``."""
    value = json.loads(data)
    if not (isinstance(value, dict) and value.get("schema") == CHECK_SCHEMA and isinstance(value.get("folder"), str)
            and isinstance(value.get("batch"), int) and all(is_hex(value.get(name))
                                                            for name in ("base_tree", "before", "after"))
            and isinstance(value.get("rows"), list)):
        raise ValueError("the record has a field of the wrong type")
    rows = []
    for row in value["rows"]:
        claim = row.get("claim") if isinstance(row, dict) else None
        if not (isinstance(row, dict) and isinstance(row.get("key"), str) and isinstance(row.get("cut"), bool)
                and isinstance(claim, list) and len(claim) == 2 and all(isinstance(part, str) for part in claim)):
            raise ValueError("a row of the record has a field of the wrong type")
        rows.append(RowClaim(key=row["key"], claim=(claim[0], claim[1]), test_id=str(row.get("test_id")),
                             cut=row["cut"]))
    return CheckRecord(folder=value["folder"], base_tree=value["base_tree"], batch=value["batch"],
                       before=value["before"], after=value["after"], rows=tuple(rows))


def history_problems(ledger: Mapping, entries: Mapping[int, Mapping], record_place: tuple[Path, str],
                     upto: int) -> list[Problem]:
    """Each batch of ``entries`` against its check record (ruling 45). ``record_place`` is (the store, the run folder).

    ``upto`` is the newest batch that a restore row can have: N for
    ``ids --batch N``, the last batch for ``ledger verify``. A store with no
    record of the run gives the one line ``OTHER_CLONE`` (ruling 50).
    """
    store, folder = record_place
    records = read_records(store, folder, ledger.get("base_tree"))
    if entries and not records:
        # Ruling 50: no record of the run at all is one cause, so it is one line, not one line for each batch.
        return [Problem(None, OTHER_CLONE.format(folder=one_line(folder)))]
    problems: list[Problem] = []
    for number in sorted(entries):
        entry = entries[number]
        found = records.get(number, [])
        if not found:
            problems.append(Problem(None, f"batch {number} has no check record in the history store of this clone: "
                                          "jacked tests ids writes one when it passes a batch, so a batch that "
                                          "it did not pass in this clone is not checked"))
            continue
        same = [record for record in found if (record.before, record.after) == (entry["before"], entry["after"])]
        if not same:
            record = found[-1]
            problems.append(Problem(None, f"batch {number}: the trees of its entry are not the trees that ids "
                                          f"checked (before {record.before[:12]}, after {record.after[:12]} in its "
                                          "check record): the entry of a checked batch is history"))
            continue
        changes = [_row_changes(record, ledger, upto) for record in same]
        if all(changes):
            first = changes[0]
            problems.append(Problem(None, f"batch {number}: its applied rows are not the rows that ids checked "
                                          f"({len(first)} {'change' if len(first) == 1 else 'changes'}, such as "
                                          f"{first[0]}): the rows of a checked batch are history, and only the "
                                          "restore of a cut test can change one"))
    return problems


def _row_changes(record: CheckRecord, ledger: Mapping, upto: int) -> list[str]:
    """Each difference between the rows of ``record`` and the applied rows of its batch now, as a short text."""
    now = batch_rows(ledger, record.batch)
    then = {row.key: row for row in record.rows}
    changes = []
    for key in sorted(set(now) | set(then)):
        if key not in then:
            changes.append(f"the row {one_line(key)} is new")
        elif key not in now:
            if not _restored(then[key], ledger, (record.batch, upto)):
                changes.append(f"the row {one_line(key)} is gone")
        elif claim_of(now[key]) != then[key].claim:
            changes.append(f"the row {one_line(key)} changed")
    return changes


def _restored(then: RowClaim, ledger: Mapping, batches: tuple[int, int]) -> bool:
    """Ruling 47: a cut row of batch k is now a retain row, applied, of a batch M (k < M <= upto), with its reason.

    The row keeps its key and its test. The ID rules of batch M check that
    the test is back, and the record of M holds the row.
    """
    batch, upto = batches
    rows = ledger.get("rows")
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, Mapping) and row.get("key") == then.key:
            later = row.get("batch")
            return (then.cut and row.get("mark") == "retain" and row.get("status") == "applied"
                    and isinstance(later, int) and batch < later <= upto and has_text(row.get("restore_reason"))
                    and row.get("id") == then.test_id)
    return False
