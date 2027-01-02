"""What the service starts and stops with the app (``jacked.api.main`` runs both ends).

Each part is read when it is used, so a test that replaces
``serve_lifespan.start`` or ``keep_awake.KEEPER`` reaches it. A part that
fails never stops the app from starting or from shutting down.
"""

from __future__ import annotations

import asyncio
import logging

from jacked.service import keep_awake, serve_lifespan

logger = logging.getLogger(__name__)


async def start(app) -> None:
    """One tailscale serve check before serving and then the watch, and the stored Keep Awake hold."""
    await serve_lifespan.start()
    try:
        await asyncio.to_thread(keep_awake.KEEPER.resume, getattr(app.state, "db", None))
        keep_awake.guard_console_end()
    except Exception as exc:  # noqa: BLE001 - the server always starts
        logger.warning("Keep Awake did not resume (%s). The server starts.", type(exc).__name__)


def stop(app) -> None:
    """Drop the Keep Awake hold (its stored state stays), then stop the tailscale serve watch."""
    try:
        keep_awake.KEEPER.shutdown()
    except Exception as exc:  # noqa: BLE001 - shutdown must continue
        logger.warning("Keep Awake did not shut down (%s)", type(exc).__name__)
    serve_lifespan.stop_watch()
