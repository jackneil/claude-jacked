"""Prune the history store: delete the runs and the collections before a date, on request (``jacked tests prune``).

A pure move from ``history`` (round 3 of the Task 2 fixes, when ``history``
passed 400 lines). Each record is a meta file and a data file. A temporary
file of a write that stopped is deleted only when it is older than
``ORPHAN_AGE``.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from jacked.testdiet.history import (
    COLLECTIONS,
    IDS_SUFFIX,
    META_SUFFIX,
    RUN_ID_RE,
    RUNS,
    TESTS_SUFFIX,
    id_time,
    is_run_id,
)
from jacked.testdiet.model import emit, error_text

#: The data file of each folder of the store. The meta file of each is ``META_SUFFIX``, written last.
_DATA_SUFFIX = {RUNS: TESTS_SUFFIX, COLLECTIONS: IDS_SUFFIX}
#: A tests file with no meta file is a write that is in progress or that
#: stopped. A write takes milliseconds, so ``prune`` deletes such a file only
#: when its run ID is older than this margin. It is a margin for a live
#: writer, not a limit on data.
ORPHAN_AGE = timedelta(hours=24)


class PruneError(OSError):
    """``prune`` could not delete some files.

    ``deleted`` holds the run IDs that are gone. ``failed`` holds each file
    name that stays, with the class name of its error.
    """

    def __init__(self, deleted: list[str], failed: list[tuple[str, str]]):
        names = ", ".join(f"{name} ({error})" for name, error in failed)
        super().__init__(f"prune could not delete {len(failed)} file(s): {names}")
        self.deleted = deleted
        self.failed = failed


#: The temporary file of an atomic write: ".<run or collection file>.<random>.tmp".
_TEMP_RE = re.compile(rf"\.(?P<id>{RUN_ID_RE.pattern})(?:{re.escape(META_SUFFIX)}|{re.escape(TESTS_SUFFIX)}"
                      rf"|{re.escape(IDS_SUFFIX)})\.[A-Za-z0-9_]+\.tmp", re.ASCII)


def _prune_temp_files(runs: Path, names: set[str], orphan_limit: datetime, dry_run: bool) -> None:
    """Delete each temporary file of a write that stopped more than ``ORPHAN_AGE`` ago. One line gives the count.

    Such a file is never a run: a write that a hard stop or a power loss cut.
    A young one can still be in progress, so it stays.
    """
    stale = sorted(name for name in names if (match := _TEMP_RE.fullmatch(name))
                   and is_run_id(match.group("id")) and id_time(match.group("id")) < orphan_limit)
    gone = 0
    for name in stale:
        if dry_run:
            gone += 1
            continue
        try:
            (runs / name).unlink(missing_ok=True)
            gone += 1
        except OSError as exc:
            emit(f"cannot delete the temporary file {name} ({error_text(exc)})")
    if gone:
        what = "1 temporary file" if gone == 1 else f"{gone} temporary files"
        emit(f"{'would delete' if dry_run else 'deleted'} {what} of a write that stopped.")


def prune(store: Path, before: date, *, now: datetime | None = None, dry_run: bool = False) -> list[str]:
    """Delete each run whose UTC date is before ``before``. Return the deleted run IDs, sorted.

    With ``dry_run``, delete nothing, and return the IDs that a prune deletes.
    A temporary file of a write that stopped more than ``ORPHAN_AGE`` ago
    also goes (``_prune_temp_files``), at any date.

    For a complete run, the meta file goes first, so the run is gone in one
    step, and then its tests file. A tests file with no meta file is a write
    that is in progress or that stopped: it goes only when its run ID is
    also more than 24 hours (``ORPHAN_AGE``) before ``now``. A file that is
    not a run file stays. ``now`` must be an aware datetime. When a file
    cannot be deleted, the other files still go, and then ``PruneError``
    names each file that stays and holds the deleted IDs.
    """
    return _prune(Path(store) / RUNS, before, now, dry_run)


def prune_collections(store: Path, before: date, *, now: datetime | None = None,
                      dry_run: bool = False) -> list[str]:
    """Delete each ID collection whose UTC date is before ``before``, by the rules of ``prune``.

    Return the deleted collection IDs, sorted. The meta file goes first, then
    the IDs file. ``PruneError`` holds the deleted IDs, as for ``prune``.
    """
    return _prune(Path(store) / COLLECTIONS, before, now, dry_run)


def _prune(folder: Path, before: date, now: datetime | None, dry_run: bool) -> list[str]:
    """The prune of one folder of the store: ``runs`` or ``collections``, each with its data suffix."""
    if now is not None and now.tzinfo is None:
        raise ValueError("now must be an aware datetime (UTC)")
    data_suffix = _DATA_SUFFIX[folder.name]
    try:
        names = set(os.listdir(folder))
    except FileNotFoundError:
        return []
    limit = f"{before:%Y%m%d}"
    orphan_limit = (now or datetime.now(timezone.utc)) - ORPHAN_AGE
    _prune_temp_files(folder, names, orphan_limit, dry_run)
    found: dict[str, set[str]] = {}
    for name in names:
        for suffix in (META_SUFFIX, data_suffix):
            run_id = name[: -len(suffix)]
            if name.endswith(suffix) and is_run_id(run_id):
                if run_id[:8] < limit:
                    found.setdefault(run_id, set()).add(suffix)
    deleted: list[str] = []
    failed: list[tuple[str, str]] = []
    for run_id in sorted(found):
        suffixes = found[run_id]
        if META_SUFFIX not in suffixes and id_time(run_id) >= orphan_limit:
            continue  # a write can still be in progress
        if dry_run:
            deleted.append(run_id)
            continue
        gone = False
        for suffix in (META_SUFFIX, data_suffix):
            if suffix not in suffixes:
                continue
            try:
                (folder / f"{run_id}{suffix}").unlink(missing_ok=True)
            except OSError as exc:
                failed.append((f"{run_id}{suffix}", type(exc).__name__))
                if suffix == META_SUFFIX:
                    break  # the run still exists; keep its tests file
            else:
                gone = True
        if gone:
            deleted.append(run_id)
    if failed:
        raise PruneError(deleted, failed)
    return deleted
