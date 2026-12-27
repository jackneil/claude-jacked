"""Is an issue queue cache too old, and did the refresher stop?

The open work step of the SessionStart hook (``jacked.data.hooks.issue_queue``)
asks these two questions. They live here, not in the hook module, for the
500-line module limit, the same way ``jacked.git_reality_read`` holds the git
reads of the git reality step. This module reads one small file and starts no
process. It never imports the refresher.

A stale cache has two causes. The refresher skips a project with no activity
for 24 hours, so a project that was idle has an old cache, and that is not a
fault. Or the refresher itself stopped. The heartbeat file tells the two
apart. The refresher keeps it in the folder of the cache files::

    <jacked home>/.claude/jacked/issue-queue/last-pass.json
    {"passed_at": "2026-11-05T09:50:00+00:00"}

``passed_at`` is the time of the last healthy pass: a pass that wrote a cache,
or a pass with no failure when no earlier failure is open. While the passes
fail, the refresher keeps the old ``passed_at`` and adds ``"failing": true``
(``jacked.service.issue_queue_health``). The hook reads ``passed_at`` only.
When the cache is stale and the heartbeat is missing, cannot be used, or is 24
hours old too, the refresher stopped, and the hook prints ``STALE_LINE``
(#403).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jacked.regular_file import read_regular

logger = logging.getLogger(__name__)

#: The one line for a stale cache. The date is parsed and formatted again, so
#: no text of the cache file gets into it.
STALE_LINE = "Open work (GitHub): the issue queue was not refreshed since {date}."

#: A cache this old, or older, shows no issue. A heartbeat this old, or older,
#: means that the refresher stopped, and then the step prints ``STALE_LINE``.
STALE_AFTER = timedelta(hours=24)

#: A timestamp further in the future than this cannot be used (a clock jump).
FUTURE_SKEW = timedelta(minutes=5)

#: The most bytes of the heartbeat file. It holds one timestamp and one flag.
MAX_HEARTBEAT_BYTES = 4 * 1024


class NoBlock(Exception):
    """The cache cannot give a block. The message is the DEBUG reason."""


def stale_line(refreshed_at: str, now: datetime) -> str:
    """``STALE_LINE`` with the UTC date when the cache is too old, else "".

    Raises ``NoBlock`` when the timestamp cannot be used.

    >>> noon = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
    >>> stale_line("2026-11-03T12:00:00+00:00", noon)
    'Open work (GitHub): the issue queue was not refreshed since 2026-11-03.'
    >>> stale_line("2026-11-05T11:50:00+00:00", noon)
    ''
    """
    try:
        stamp = datetime.fromisoformat(refreshed_at)
    except ValueError:
        raise NoBlock("the refreshed_at timestamp is not ISO 8601") from None
    if stamp.tzinfo is None:
        raise NoBlock("the refreshed_at timestamp has no time zone")
    age = now - stamp
    if age < -FUTURE_SKEW:
        raise NoBlock("the refreshed_at timestamp is in the future")
    if age < STALE_AFTER:
        return ""
    return STALE_LINE.format(date=stamp.astimezone(timezone.utc).date().isoformat())


def read_heartbeat(heartbeat: Path) -> dict:
    """The JSON object in the heartbeat file. Raises when there is none."""
    beat = json.loads(read_regular(heartbeat, MAX_HEARTBEAT_BYTES).decode("utf-8"))
    if not isinstance(beat, dict):
        raise TypeError("the heartbeat is not an object")
    return beat


def heartbeat_age(beat: dict, now: datetime) -> timedelta:
    """The time since ``passed_at``. Raises when that time cannot be used.

    The refresher keeps an old ``passed_at`` by this same rule, so the two
    sides agree on which one is good.

    >>> noon = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
    >>> heartbeat_age({"passed_at": "2026-11-05T09:50:00+00:00", "failing": True}, noon)
    datetime.timedelta(seconds=7800)
    """
    age = now - datetime.fromisoformat(beat["passed_at"])  # no time zone: TypeError
    if age < -FUTURE_SKEW:
        raise ValueError("passed_at is in the future")
    return age


def refresher_alive(heartbeat: Path, now: datetime) -> bool:
    """True when a pass of the refresher was healthy inside ``STALE_AFTER``.

    ``heartbeat`` is the file that the refresher writes. Any heartbeat that
    cannot be used counts as a refresher that stopped: the line can then be
    wrong for one session, but a dead refresher never hides. Never raises.

    >>> refresher_alive(Path("no-such-folder") / "last-pass.json", datetime.now(timezone.utc))
    False
    """
    try:
        return heartbeat_age(read_heartbeat(heartbeat), now) < STALE_AFTER
    except Exception as exc:  # noqa: BLE001 -- missing, a folder, too large, not JSON, a wrong shape
        logger.debug("issue queue: no usable heartbeat (%s)", type(exc).__name__)
        return False
