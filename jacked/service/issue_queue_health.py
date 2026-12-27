"""The health of the issue queue refresher: its warnings and its heartbeat file.

``jacked.service.issue_queue_refresh`` calls ``record_pass`` one time for each
pass, and ``log_skip`` for each failure. The code is here, not there, for the
500-line module limit.

The heartbeat file ``last-pass.json`` (``heartbeat_path``) holds the result of
the last passes, so it survives a restart of the service:

- A pass that wrote one cache or more: ``{"passed_at": <now>}``.
- A pass that wrote none and had a failure, and a pass that found no gh: the
  old ``passed_at`` stays, and the file gets ``"failing": true``. So the 24
  hours of the hook count from the last healthy pass. With no old
  ``passed_at`` that the hook can use, the file holds ``failing`` only.
- A pass that wrote none and had no failure (no active project, or none that
  needs gh) says nothing about gh. It leaves a file that says ``failing`` as it
  is, and writes ``{"passed_at": <now>}`` over any other.

``jacked.issue_queue_stale`` holds the rule of the hook, which reads
``passed_at`` only.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone

from jacked.atomic_io import atomic_write_text
from jacked.data.hooks.issue_queue import heartbeat_path
from jacked.issue_queue_stale import heartbeat_age, read_heartbeat

#: The logger of the refresher, so one name finds every line about it.
logger = logging.getLogger("jacked.service.issue_queue_refresh")

#: The failure reasons that this process logged at WARNING since the last
#: recovery. The refreshes run in worker threads, so each use is under the lock.
_warned_skips: set[str] = set()
_warned_skips_lock = threading.Lock()


def log_skip(what: str, reason: object) -> None:
    """Log one failure: the first one for each reason at WARNING, a repeat at DEBUG.

    The reason alone is the key, not the repository: gh that is not found
    stops every repository, and one line says so. ``record_pass`` forgets the
    reasons after a recovery, so the next outage is a WARNING again.

    >>> log_skip("a repo", "a doctest reason")
    >>> "a doctest reason" in _warned_skips
    True
    """
    text = str(reason)
    with _warned_skips_lock:
        first = text not in _warned_skips
        _warned_skips.add(text)
    logger.log(
        logging.WARNING if first else logging.DEBUG,
        "issue queue refresh: skip %s (%s)", what, text,
    )


def _last_beat() -> dict:
    """What the heartbeat file says, or {} when it is missing or cannot be used."""
    try:
        return read_heartbeat(heartbeat_path())
    except FileNotFoundError:  # no pass ran before this one
        return {}
    except Exception as exc:  # noqa: BLE001 -- a folder, too large, not JSON: never fail the pass
        log_skip("the heartbeat", f"the read failed: {type(exc).__name__}")
        return {}


def _failing(old: dict, now: datetime) -> dict:
    """The heartbeat of a pass that only failed: the last healthy time stays.

    >>> now = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
    >>> _failing({"passed_at": "2026-11-05T09:50:00+00:00"}, now)
    {'passed_at': '2026-11-05T09:50:00+00:00', 'failing': True}
    >>> _failing({"passed_at": "2027-01-01T00:00:00+00:00"}, now), _failing({}, now)
    ({'failing': True}, {'failing': True})
    """
    try:
        heartbeat_age(old, now)
    except (KeyError, TypeError, ValueError):  # the hook cannot use this time, so it is not kept
        return {"failing": True}
    return {"passed_at": old["passed_at"], "failing": True}


def record_pass(*, written: bool, failed: bool) -> None:
    """Keep the result of one pass (see the module docstring). Never raises.

    ``written``: the pass wrote a cache. ``failed``: a repository failed, or
    the pass found no gh. A pass that wrote a cache with no failure is a
    recovery, so the next failure is a WARNING again. A heartbeat that cannot
    be written is a failure too: it must not give one WARNING for each pass.
    """
    now = datetime.now(timezone.utc)
    beat = {"passed_at": now.isoformat(timespec="seconds")}
    if not written:
        old = _last_beat()
        if failed:
            beat = _failing(old, now)
        elif old.get("failing") is True:
            return
    try:
        atomic_write_text(heartbeat_path(), json.dumps(beat) + "\n", mode=0o600)
    except Exception as exc:  # noqa: BLE001 -- the caches of this pass are already good
        log_skip("the heartbeat", f"the write failed: {type(exc).__name__}")
        return
    if written and not failed:
        with _warned_skips_lock:
            _warned_skips.clear()
