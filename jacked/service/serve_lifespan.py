"""The app lifespan of the raw TCP forward check (``jacked.service.serve_forward``).

``jacked.api.main`` runs :func:`start` before the server serves and
:func:`stop_watch` at shutdown. Every name of ``serve_forward`` is read when
it is used, so a test that replaces ``serve_forward.PROBE`` reaches it.
"""

from __future__ import annotations

import asyncio
import logging

from jacked.service import serve_config, serve_forward

logger = logging.getLogger(__name__)


async def start() -> None:
    """The app lifespan start: one check before the server serves, then the watch.

    The first check runs on a daemon thread, bounded by ``serve_forward.STUCK_SECONDS``.
    A check that runs longer goes on in the background, and no executor
    thread holds the shutdown of the loop. The server always starts.
    """
    try:
        await asyncio.wait_for(_first_check_on_a_daemon_thread(), timeout=serve_forward.STUCK_SECONDS)
    except TimeoutError:
        serve_forward.PROBE.note_stuck()
        logger.warning(
            "The first tailscale serve check did not end in %d s. The server starts, "
            "and the check goes on in the background.",
            int(serve_forward.STUCK_SECONDS),
        )
    except Exception as exc:  # noqa: BLE001 - the server always starts
        logger.warning("The first tailscale serve check failed (%s). The server starts.", type(exc).__name__)
    try:
        serve_forward.PROBE.watch()
    except Exception as exc:  # noqa: BLE001 - the server always starts
        logger.warning("The tailscale serve watch did not start (%s).", type(exc).__name__)


def _first_check_on_a_daemon_thread() -> asyncio.Future:
    """Run ``serve_forward.PROBE.first_check`` on a daemon thread. The future ends when it ends."""
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def finish(error: Exception | None) -> None:
        if done.done():  # start() stopped waiting (its bound passed)
            return
        if error is None:
            done.set_result(None)
        else:
            done.set_exception(error)

    def check() -> None:
        error = None
        try:
            serve_forward.PROBE.first_check()
        except Exception as exc:  # noqa: BLE001 - start() logs it
            error = exc
        try:
            loop.call_soon_threadsafe(finish, error)
        except RuntimeError:
            pass  # the loop closed after start() returned

    serve_forward._spawn_daemon(check)
    return done


def stop_watch() -> None:
    """The app lifespan end: stop the watch, then write every folded count (ruling PR2-B).

    A check in flight can still fold a bind error, so the flush waits for it
    first, at most ``serve_forward.STUCK_SECONDS`` (review L4). The flush
    writes the folded bind-error counts and the folded DENIED counts (L8).
    """
    serve_forward.PROBE.stop_watch()
    if not serve_forward.PROBE.wait_idle(serve_forward.STUCK_SECONDS):
        logger.warning(
            "A tailscale serve check still ran when the service stopped. A count that it folds after "
            "this line is not written."
        )
    serve_config.flush_folded(every=True)
