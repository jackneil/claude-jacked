"""Pause switches for the background loops of the service.

An operator uses these switches to find the loop that makes the process
grow. Pause one loop, watch the private bytes in
``GET /api/admin/debug/memory``, then resume the loop. The routes are in
``jacked.api.routes.debug`` and answer loopback clients only.

Each loop that ``jacked.api.main`` starts calls :func:`next_tick` before
each tick::

    while await next_tick("token_refresh", TOKEN_REFRESH_INTERVAL):
        ...

``next_tick`` waits for the delay, then waits while the loop is paused, and
then returns True. A pause stops a loop before its next tick. A tick that
started before the pause runs to its end.

Each pause has a time limit: from :data:`PAUSE_MINUTES_MIN` to
:data:`PAUSE_MINUTES_MAX` minutes, :data:`PAUSE_MINUTES_DEFAULT` when the
operator gives none. At the limit the loop resumes by itself, so a forgotten
pause cannot stop token refresh for long. To pause for longer, pause again:
a pause of a paused loop sets a new limit. The log gets one line at each
pause, with the resume time, one line at a resume by the operator, and one
line at a resume by the limit. A pause of ``token_refresh`` also says that
tokens can expire while it is paused.

The state is a dict of names behind a ``threading.Lock``, not an asyncio
primitive: the tray restarts the server on a new event loop in the same
process, and an asyncio primitive is bound to one loop. For the same reason
a pause stays in effect across that restart until the operator resumes the
loop or the limit comes: nothing in the lifespan clears it, and
``tests/unit/test_debug_memory.py`` pins that.

A pause ends at the EARLIER of two deadlines: :data:`wall_clock` at the
pause plus the limit, and :data:`clock` (monotonic) at the pause plus the
limit. Ending early is the safe direction. The wall deadline counts the time
that the machine sleeps (a monotonic clock does not on macOS and Linux), so
a laptop that sleeps through a 30 minute ``token_refresh`` pause resumes
refresh when it wakes. The wall deadline also catches a forward step of the
wall clock. The monotonic deadline catches a backward step (NTP, a manual
change), which would otherwise make a pause longer than its limit. The
resume time in the answers and in the log is the wall deadline. A test
replaces both clocks. ``tests/unit/test_debug_memory.py`` walks the source: each loop that
``main.py`` starts has its name in :data:`LOOPS` and calls ``next_tick`` with
that name, or it is in :data:`NOT_SWITCHABLE` with the reason.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

# The name of each loop is the name of its function in main.py's lifespan,
# with no leading underscore and no "_loop" suffix.
LOOPS: tuple[str, ...] = (
    "accounts_watch",
    "active_account_poll",
    "active_poll_watchdog",
    "all_accounts_refresh",
    "full_sweep",
    "heal_sweep",
    "issue_queue_refresh",
    "live_monitor",
    "logs_watch",
    "process_alive_sweeper",
    "profile_backfill",
    "session_accounts_watch",
    "session_observation",
    "stuck_checking_watchdog",
    "token_refresh",
)

# Tasks that main.py starts that have no switch, with the reason.
NOT_SWITCHABLE: dict[str, str] = {
    "initial_scan": "It runs one scan at start and then stops. It has no tick to pause.",
}

# How often a paused loop looks at its switch again.
PAUSE_POLL_SECONDS = 1.0

# The time limit of a pause, in minutes. 1440 is one day: the limit exists so
# that a forgotten pause cannot outlive token refresh, and a longer bisection
# is a second pause. It also keeps the resume time inside the datetime range.
PAUSE_MINUTES_MIN = 1
PAUSE_MINUTES_MAX = 1440
PAUSE_MINUTES_DEFAULT = 30

# Loops whose pause has a cost that the operator must know about.
PAUSE_RISKS = {
    "token_refresh": "Tokens can expire while this loop is paused.",
}

# The two clocks of a pause limit. A pause ends at the earlier of its two
# deadlines (see the module docstring). A test replaces them.
clock = time.monotonic
wall_clock = time.time

# name -> (monotonic deadline, wall deadline). The answers show the wall one.
_paused: dict[str, tuple[float, float]] = {}
_lock = threading.Lock()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


def _expire_locked(now: float, wall_now: float) -> list[str]:
    """Remove each pause whose first deadline has come. Return the names, sorted."""
    ended = sorted(
        name
        for name, (until, wall_until) in _paused.items()
        if until <= now or wall_until <= wall_now
    )
    for name in ended:
        del _paused[name]
    return ended


def _log_auto_resume(names: list[str]) -> None:
    for name in names:
        logger.info("Background loop %s is resumed by itself at the end of its pause", name)


def _expire() -> None:
    with _lock:
        ended = _expire_locked(clock(), wall_clock())
    _log_auto_resume(ended)


def _known(name: str) -> str:
    if name not in LOOPS:
        raise KeyError(name)
    return name


def pause(name: str, minutes: int = PAUSE_MINUTES_DEFAULT) -> bool:
    """Pause the loop ``name`` for ``minutes``. Return True when it was running.

    A pause of a paused loop sets a new limit and returns False. A name that
    is not in :data:`LOOPS` raises ``KeyError``. A ``minutes`` value outside
    :data:`PAUSE_MINUTES_MIN` to :data:`PAUSE_MINUTES_MAX` raises
    ``ValueError``.

    >>> pause("token_refresh"), pause("token_refresh", 5), [p["loop"] for p in paused()]
    (True, False, ['token_refresh'])
    >>> resume("token_refresh"), resume("token_refresh"), paused()
    (True, False, [])
    """
    if not PAUSE_MINUTES_MIN <= minutes <= PAUSE_MINUTES_MAX:
        raise ValueError(
            f"a pause is from {PAUSE_MINUTES_MIN} to {PAUSE_MINUTES_MAX} minutes"
        )
    _known(name)
    now, wall_now = clock(), wall_clock()
    shown = wall_now + minutes * 60
    with _lock:
        ended = _expire_locked(now, wall_now)
        was_running = name not in _paused
        _paused[name] = (now + minutes * 60, shown)
    _log_auto_resume(ended)
    risk = PAUSE_RISKS.get(name)
    logger.warning(
        "Background loop %s is paused by the debug switch for %d minutes, until %s%s",
        name,
        minutes,
        _iso(shown),
        f". {risk}" if risk else "",
    )
    return was_running


def resume(name: str) -> bool:
    """Resume the loop ``name``. Return True when this call resumed it.

    A name that is not in :data:`LOOPS` raises ``KeyError``.
    """
    _known(name)
    with _lock:
        ended = _expire_locked(clock(), wall_clock())
        resumed = _paused.pop(name, None) is not None
    _log_auto_resume(ended)
    if resumed:
        logger.info("Background loop %s is resumed by the debug switch", name)
    return resumed


def is_paused(name: str) -> bool:
    """Whether the loop ``name`` is paused now. A pause past its limit ends."""
    _expire()
    with _lock:
        return name in _paused


def paused() -> list[dict]:
    """Each paused loop and the time it resumes by itself, sorted by name."""
    _expire()
    with _lock:
        return [
            {"loop": name, "resumes_at": _iso(shown)} for name, (_until, shown) in sorted(_paused.items())
        ]


def reset() -> None:
    """Resume every loop and write no log line. The tests call this."""
    with _lock:
        _paused.clear()


async def next_tick(name: str, delay: float | None = None) -> bool:
    """Wait ``delay`` seconds, then wait while ``name`` is paused. Return True.

    A loop uses it as its condition: ``while await next_tick(name, delay):``.
    A loop that sleeps at the end of its tick gives no delay. A delay of 0
    still calls ``asyncio.sleep(0)``, as the loop did before the switch, so
    the loop gives the event loop one turn.
    """
    if delay is not None:
        await asyncio.sleep(delay)
    while is_paused(name):
        await asyncio.sleep(PAUSE_POLL_SECONDS)
    return True
