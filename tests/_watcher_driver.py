"""The one test driver of the database watcher loops (jacked/api/watchers.py).

The loops read PRAGMA data_version on their own connection. That value moves
only when another connection writes, so a test uses a temporary database
file and writes through a second connection. ``drive`` replaces the sleep of
the loop: each sleep runs the next action of a script in a worker thread
(the Database refuses the event loop), and the sleep after the last one
ends the loop. A fake wall clock moves 3 s for each cycle, so a timer-based
broadcast would show up in a test.
"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jacked.api import watchers


def drive(loop, db, actions, idle_cycles=3, *, quiet_first_cycle=True):
    """Run a watcher loop: one quiet cycle, each action in its own cycle, then idle.

    The loop seeds before its first sleep. With ``quiet_first_cycle`` False,
    the first action runs inside the first sleep, between the seed and the
    first tick. The return value is the list of broadcast calls.
    """
    registry = MagicMock()
    registry.client_count = 1
    registry.broadcast = AsyncMock()
    app = SimpleNamespace(state=SimpleNamespace(db=db, ws_registry=registry))
    script = ([None] if quiet_first_cycle else []) + list(actions)
    script += [None] * idle_cycles
    real_sleep = asyncio.sleep
    clock = {"now": 1_800_000_000.0}

    async def _sleep(_seconds):
        if not script:
            raise asyncio.CancelledError
        clock["now"] += 3.0
        action = script.pop(0)
        if action is not None:
            await asyncio.to_thread(action)
        await real_sleep(0)

    with (
        patch.object(watchers.asyncio, "sleep", _sleep),
        patch.object(time, "time", lambda: clock["now"]),
    ):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(loop(app, interval=0))
    return registry.broadcast.await_args_list
