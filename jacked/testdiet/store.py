"""Read one record of the history store by its run ID.

``jacked.testdiet.history`` writes and lists the runs. This module holds the
readers that the /test-diet commands add, so ``history.py`` does not grow.
"""

from __future__ import annotations

from pathlib import Path

from jacked.testdiet import history
from jacked.testdiet.model import RunMeta


def run_meta(store: Path, run_id) -> RunMeta | None:
    """Return the record of the run ``run_id`` in ``store``, or None when it is not there or not a run ID.

    A damaged record is not there: ``history.iter_runs`` prints one warning for it.
    """
    if not history.is_run_id(run_id):
        return None
    return next((meta for meta in history.iter_runs(store) if meta.id == run_id), None)
