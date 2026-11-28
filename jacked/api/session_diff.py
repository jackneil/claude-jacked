"""Decide whether a new read of the open sessions is a visible change.

The session watcher reads ``Database.get_active_session_states`` after each
write to the database. It sends ``sessions_changed`` only when this module
says that the page would show something new.

For each session, ``snapshot`` keeps two values:

* a hash of the whole row, with the event-time columns removed;
* the activity time (``last_activity_at``, else ``detected_at``).

The hash removes these columns, and only these columns:

* ``last_activity_at``: each heartbeat writes it. The writers are the hook
  heartbeat and the hook observation update, ``write_span`` when it touches
  an open span, ``Database.heartbeat_session`` and
  ``Database.bump_all_stale_sessions`` (the sweeper). The page shows it only
  as an "ago" age and as a sort key. The activity rule below sends a move of
  the floor or more. The watcher compares each read with the state that it
  last broadcast (``_watch_database`` in ``jacked.api.watchers``), so
  heartbeats add up: the one that is the floor past the last value sent
  broadcasts, and the age and the order on the page lag by less than the
  floor.
* ``observed_at``: each observation writes it. It is the publish time of
  the credential snapshot that the hook read (``write_span`` and the hook
  observation update, both with ``COALESCE``). The page does not show it.
  ``/api/auth/session-states`` sends it only as ``freshness`` and as
  ``observed_configuration.observed_at``, and no page code reads them.

Every other column stays in the hash, so any write that the page can show
or group by is a change: an account, an email, a new span (``detected_at``),
a scope, an evidence value, an observation state, a repo or a subagent tag.

``changed`` is True when a session enters or leaves the set, when its hash
changes, or when its activity time moves forward by the floor or more. The
floor is the shortest staleness setting (``MIN_SESSION_STALENESS_MINUTES``
in ``jacked.web.database``): a page with that setting can have dropped the
session already (a resurrection), and an active session gets a broadcast
once for each floor of activity, so its age and its order stay current.

>>> rows = [{"session_id": "s1", "account_id": 1,
...          "detected_at": "2026-11-26T10:00:00+00:00",
...          "last_activity_at": "2026-11-26T10:00:00+00:00"}]
>>> before = snapshot(rows)
>>> heartbeat = snapshot([dict(rows[0], last_activity_at="2026-11-26T10:02:00+00:00")])
>>> changed(before, heartbeat)
False
>>> back = snapshot([dict(rows[0], last_activity_at="2026-11-26T10:07:00+00:00")])
>>> changed(before, back)
True
>>> changed(before, snapshot([dict(rows[0], account_id=2)]))
True
>>> changed(before, {})
True
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone

from jacked.api.dashboard_digest import stable_hash
from jacked.web.database import MIN_SESSION_STALENESS_MINUTES

# Columns that change on each heartbeat or observation. The module
# docstring names the writers and why the page does not need them.
EVENT_TIME_COLUMNS = frozenset({"last_activity_at", "observed_at"})

Snapshot = dict[str, tuple[str, str | None]]


def _row_hash(row: Mapping) -> str:
    return stable_hash({k: v for k, v in row.items() if k not in EVENT_TIME_COLUMNS})


def snapshot(rows: Iterable[Mapping]) -> Snapshot:
    """Return session ID to (row hash, activity time) for each row.

    >>> snap = snapshot([{"session_id": "s1", "detected_at": "t0",
    ...                   "last_activity_at": None}])
    >>> snap["s1"][1]
    't0'
    """
    result: Snapshot = {}
    for row in rows:
        activity = row.get("last_activity_at") or row.get("detected_at")
        result[str(row.get("session_id"))] = (_row_hash(row), activity)
    return result


def _parse(value: str | None) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _resurrected(before: str | None, after: str | None, floor: timedelta) -> bool:
    if before == after:
        return False
    old, new = _parse(before), _parse(after)
    if old is None or new is None:
        # An unreadable time that moves: send the update, never hide it.
        return True
    return new - old >= floor


def changed(
    previous: Snapshot,
    current: Snapshot,
    *,
    floor_minutes: int = MIN_SESSION_STALENESS_MINUTES,
) -> bool:
    """Return True when the page would show a change.

    >>> changed({}, {})
    False
    >>> changed({"s1": ("h", "2026-11-26T10:00:00+00:00")},
    ...         {"s1": ("h", "2026-11-26T10:04:59+00:00")})
    False
    >>> changed({"s1": ("h", "2026-11-26T10:00:00+00:00")},
    ...         {"s1": ("h", "2026-11-26T10:05:00+00:00")})
    True
    """
    if previous.keys() != current.keys():
        return True
    floor = timedelta(minutes=floor_minutes)
    for session_id, (row_hash, activity) in current.items():
        old_hash, old_activity = previous[session_id]
        if row_hash != old_hash:
            return True
        if _resurrected(old_activity, activity, floor):
            return True
    return False
