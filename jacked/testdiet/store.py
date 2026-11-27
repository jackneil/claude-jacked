"""Read the runs of the history store one time, and find a run by its ID.

``jacked.testdiet.history`` writes and lists the runs. This module holds the
readers that the /test-diet commands add, so ``history.py`` does not grow.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from jacked.testdiet import history
from jacked.testdiet.model import RunMeta


def read_runs(store: Path) -> list[RunMeta]:
    """Return each run of ``store``, newest first: one read of the store.

    A damaged record is not in the list, and ``history.iter_runs`` prints
    one warning for it. A caller reads the store one time and passes the
    list on, so the warning prints one time.
    """
    return list(history.iter_runs(store))


def run_meta(runs: Sequence[RunMeta], run_id) -> RunMeta | None:
    """Return the run ``run_id`` of ``runs`` (a list of ``read_runs``), or None when it is not there.

    >>> run_meta([], "20261126T090000000000Z-0a0b0c0d") is None
    True
    """
    if not history.is_run_id(run_id):
        return None
    return next((meta for meta in runs if meta.id == run_id), None)
