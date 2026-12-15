"""Topic-based WebSocket client registry for the jacked event bus.

Provides a single registry that tracks connected WebSocket clients and
their topic subscriptions.  Any server component can broadcast typed
events — only clients subscribed to a matching topic (or the wildcard
``*``) receive the message.

>>> registry = WebSocketRegistry()
>>> registry.client_count
0
"""

import asyncio
import json
import logging
import time
from typing import Optional

from fastapi import WebSocket

logger = logging.getLogger(__name__)

# Topics that carry a credential grant: a device sign-in code is a one-time
# grant to sign an account in on this machine. They go only to clients that
# connected direct from this machine, whoever broadcasts them and however
# (broadcast or broadcast_threadsafe), so no caller can forget the rule.
LOCAL_ONLY_TOPICS = frozenset({"provider_login_code"})

# Per-client send timeout. A zombie Chrome tab with a stuck WebSocket used to
# block the broadcast loop indefinitely — and since bulk usage refresh broadcasts
# progress events while holding _bulk_refresh_lock, one slow client could wedge
# all future refreshes behind a 409 "already in progress" response.
_SEND_TIMEOUT_SECONDS = 5.0


def _frame(topic: str, payload: Optional[dict], source: Optional[str]) -> Optional[str]:
    """The strict-JSON frame of one event, or None (with a WARNING) when the
    payload holds a non-finite number.

    >>> import json
    >>> json.loads(_frame("x", {"v": 1}, None))["source"]
    'server'
    >>> _frame("x", {"v": float("nan")}, None) is None
    True
    """
    try:
        return json.dumps(
            {
                "type": topic,
                "payload": payload or {},
                "source": source or "server",
                "timestamp": int(time.time()),
            },
            allow_nan=False,
        )
    except ValueError:
        logger.warning(
            "WebSocket broadcast dropped: topic=%s carries a non-finite number",
            topic,
        )
        return None


class WebSocketRegistry:
    """Topic-based WebSocket client registry.

    >>> r = WebSocketRegistry()
    >>> r.client_count
    0
    """

    def __init__(self):
        self._clients: dict[WebSocket, set[str]] = {}
        self._local: set[WebSocket] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    async def connect(
        self, ws: WebSocket, topics: Optional[list[str]] = None, *, local: bool = False
    ):
        """Register a WebSocket client with optional topic subscriptions.

        *local* is whether the client connected direct from this machine
        (``remote_access.request_is_local``); a topic in
        ``LOCAL_ONLY_TOPICS`` reaches only those clients.

        >>> import asyncio
        >>> r = WebSocketRegistry()
        >>> # connect() is async, tested via unit tests
        """
        self._clients[ws] = set(topics or ["*"])
        if local:
            self._local.add(ws)
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def broadcast_threadsafe(
        self, topic: str, payload: Optional[dict] = None, source: Optional[str] = None
    ) -> None:
        """Schedule a broadcast from sync or worker-thread callers.

        Falls back to publishing straight to ``jacked.desktop_events`` when no
        open event loop has active WebSocket clients yet.
        """
        loop = self._loop
        if loop is not None and not loop.is_closed():
            coro = self.broadcast(topic, payload, source=source)
            try:
                asyncio.run_coroutine_threadsafe(coro, loop)
                return
            except RuntimeError:
                coro.close()
        from jacked import desktop_events

        desktop_events.publish(topic, payload or {})

    def disconnect(self, ws: WebSocket):
        """Remove a WebSocket client from the registry.

        >>> r = WebSocketRegistry()
        >>> r.disconnect(object())  # no-op for unknown client
        """
        self._clients.pop(ws, None)
        self._local.discard(ws)

    def _targets(self, topic: str) -> list[WebSocket]:
        """Clients subscribed to *topic* or ``*``; local ones only for a
        topic in ``LOCAL_ONLY_TOPICS``."""
        local_only = topic in LOCAL_ONLY_TOPICS
        return [
            ws for ws, subs in list(self._clients.items())
            if ("*" in subs or topic in subs) and (not local_only or ws in self._local)
        ]

    async def broadcast(
        self, topic: str, payload: Optional[dict] = None, source: Optional[str] = None
    ):
        """Send an event to all clients subscribed to *topic* or ``*``.

        Every broadcast is also published to ``jacked.desktop_events``, the
        in-process feed of the native overlays. A topic in
        ``LOCAL_ONLY_TOPICS`` (a credential grant, such as a device sign-in
        code) goes only to clients that connected direct from this machine:
        a remote dashboard the mutation gate refuses must not see it.

        Sends happen in parallel with a per-client timeout so one stuck
        socket (e.g. backgrounded Chrome tab with full send buffer) cannot
        block other clients or the caller. Dead / timed-out clients are
        pruned from the registry.

        The message is strict JSON. ``JSON.parse`` in the browser refuses the
        bare ``NaN`` and ``Infinity`` tokens, and a refused frame loses the
        whole message, so a payload that holds a non-finite number is not
        sent. A WARNING names the topic, never the payload.
        """
        message = _frame(topic, payload, source)
        if message is None:
            return

        from jacked import desktop_events

        desktop_events.publish(topic, payload or {})

        targets = self._targets(topic)
        if not targets:
            return

        async def _send(ws: WebSocket) -> Optional[WebSocket]:
            try:
                await asyncio.wait_for(ws.send_text(message), timeout=_SEND_TIMEOUT_SECONDS)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(
            *(_send(ws) for ws in targets), return_exceptions=False
        )
        for dead_ws in (r for r in results if r is not None):
            self.disconnect(dead_ws)
            logger.debug("Pruned dead / slow WebSocket client")

    @property
    def client_count(self) -> int:
        """Number of currently connected clients.

        >>> WebSocketRegistry().client_count
        0
        """
        return len(self._clients)

    def has_subscribers(self, topic: str) -> bool:
        """Check if any connected client is subscribed to the given topic.

        Returns True if at least one client subscribes to *topic* or ``*``.

        >>> WebSocketRegistry().has_subscribers("analytics")
        False
        """
        for subs in self._clients.values():
            if "*" in subs or topic in subs:
                return True
        return False
