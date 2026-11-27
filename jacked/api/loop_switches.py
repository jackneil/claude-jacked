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
started before the pause runs to its end. The log gets one line when a loop
is paused and one line when it is resumed.

The state is a set of names behind a ``threading.Lock``, not an asyncio
primitive: the tray restarts the server on a new event loop in the same
process, and an asyncio primitive is bound to one loop. For the same reason
a pause stays in effect across that restart until an operator resumes the
loop. ``tests/unit/test_debug_memory.py`` walks the source: each loop that
``main.py`` starts has its name in :data:`LOOPS` and calls ``next_tick`` with
that name, or it is in :data:`NOT_SWITCHABLE` with the reason.
"""

from __future__ import annotations

import asyncio
import logging
import threading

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

_paused: set[str] = set()
_lock = threading.Lock()


def _known(name: str) -> str:
    if name not in LOOPS:
        raise KeyError(name)
    return name


def pause(name: str) -> bool:
    """Pause the loop ``name``. Return True when this call paused it.

    A name that is not in :data:`LOOPS` raises ``KeyError``.

    >>> pause("token_refresh"), pause("token_refresh"), paused()
    (True, False, ['token_refresh'])
    >>> resume("token_refresh"), resume("token_refresh"), paused()
    (True, False, [])
    """
    with _lock:
        if _known(name) in _paused:
            return False
        _paused.add(name)
    logger.warning("Background loop %s is paused by the debug switch", name)
    return True


def resume(name: str) -> bool:
    """Resume the loop ``name``. Return True when this call resumed it.

    A name that is not in :data:`LOOPS` raises ``KeyError``.
    """
    with _lock:
        if _known(name) not in _paused:
            return False
        _paused.discard(name)
    logger.info("Background loop %s is resumed by the debug switch", name)
    return True


def is_paused(name: str) -> bool:
    """Whether the loop ``name`` is paused now."""
    with _lock:
        return name in _paused


def paused() -> list[str]:
    """The names of the paused loops, sorted."""
    with _lock:
        return sorted(_paused)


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
