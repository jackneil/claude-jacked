"""Tests for the in-process desktop event bus and WebSocket bridge."""

from __future__ import annotations

import asyncio

from jacked import desktop_events
from jacked.api.websocket import WebSocketRegistry


def test_subscribe_publish_and_unsubscribe():
    seen: list[tuple[str, dict]] = []
    unsub = desktop_events.subscribe(lambda t, p: seen.append((t, p)))
    before = desktop_events.subscriber_count()
    assert before >= 1
    try:
        desktop_events.publish("auto_swap_triggered", {"from_email": "a@x.com"})
        assert seen == [("auto_swap_triggered", {"from_email": "a@x.com"})]
    finally:
        unsub()
        unsub()  # idempotent
    assert desktop_events.subscriber_count() == before - 1


def test_bad_subscriber_is_isolated():
    seen: list[str] = []

    def _boom(_t, _p):
        raise RuntimeError("secret diagnostic details")

    u1 = desktop_events.subscribe(_boom)
    u2 = desktop_events.subscribe(lambda t, _p: seen.append(t))
    try:
        desktop_events.publish("usage_poll_updated", {"account_id": 1})
        assert seen == ["usage_poll_updated"]
    finally:
        u1()
        u2()


def test_ws_broadcast_publishes_to_desktop_events_even_with_zero_ws_clients():
    seen: list[tuple[str, dict]] = []
    unsub = desktop_events.subscribe(lambda t, p: seen.append((t, p)))
    try:
        reg = WebSocketRegistry()
        asyncio.run(reg.broadcast("auto_swap_stall", {"reason": "test"}))
        # NaN payloads are dropped before publishing to overlays too.
        asyncio.run(reg.broadcast("usage_poll_updated", {"pct": float("nan")}))
        assert seen == [("auto_swap_stall", {"reason": "test"})]
    finally:
        unsub()
