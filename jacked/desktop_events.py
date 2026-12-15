"""Lightweight in-process event bus bridging WebSocket broadcasts to native overlays.

``WebSocketRegistry.broadcast()`` publishes every valid event here before
returning, so Windows and macOS desktop overlays receive real-time usage,
account, auto-swap, and settings updates even when zero browser tabs are open,
with zero extra sockets or polling threads.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_subscribers: list[Callable[[str, dict], None]] = []
_failures_logged: set[tuple[str, str]] = set()  # (subscriber, exception type)


def subscribe(callback: Callable[[str, dict], None]) -> Callable[[], None]:
    """Register *callback(topic, payload)* and return an idempotent unsubscribe closure."""
    with _lock:
        if callback not in _subscribers:
            _subscribers.append(callback)

    def _unsubscribe() -> None:
        with _lock:
            try:
                _subscribers.remove(callback)
            except ValueError:
                pass

    return _unsubscribe


def subscriber_count() -> int:
    """Return the number of currently registered in-process subscribers."""
    with _lock:
        return len(_subscribers)


def publish(topic: str, payload: dict | None = None) -> None:
    """Invoke every subscriber synchronously with a shallow copy of *payload*.

    Exceptions in one subscriber never propagate or block other subscribers.
    Only ``type(exc).__name__`` is logged (never payloads or exception text):
    at WARNING the first time a subscriber fails that way, so a dead overlay
    shows in the service log, and at DEBUG after that, so it cannot flood it.
    """
    with _lock:
        targets = list(_subscribers)
    if not targets:
        return
    data = dict(payload) if payload else {}
    for cb in targets:
        try:
            cb(topic, data)
        except Exception as exc:  # noqa: BLE001 - overlay glitches must never break WS broadcasts
            key = (getattr(cb, "__qualname__", repr(cb)), type(exc).__name__)
            first = key not in _failures_logged
            _failures_logged.add(key)
            logger.log(
                logging.WARNING if first else logging.DEBUG,
                "Desktop event subscriber %s failed on topic=%s (%s)",
                key[0],
                topic,
                key[1],
            )
