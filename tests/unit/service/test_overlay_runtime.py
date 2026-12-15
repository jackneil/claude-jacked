"""The overlay runtime: HUD actions, the usage tint and the one Mini-HUD switch."""

from __future__ import annotations

import io
import re
import threading
import urllib.error

from jacked.service import loopback
from jacked.service.overlay_runtime import OverlayRuntime, tint_tray_icon
from jacked.service.usage_tooltip import UsageTooltip


class _Controller:
    def __init__(self):
        self.notices, self.pushed, self.stale = [], [], 0

    def show_notice(self, title, message):
        self.notices.append((title, message))

    def push_summary(self, data):
        self.pushed.append(data)

    def mark_stale(self):
        self.stale += 1


class _Icon:
    icon = None

    def update_menu(self):
        pass


def _runtime(icon=None, base="http://127.0.0.1:9999"):
    rt = OverlayRuntime(lambda: base, lambda: icon)
    rt._controller = _Controller()
    return rt


def test_a_hud_switch_sends_the_switch_ids_and_a_refusal_reaches_the_user(monkeypatch):
    """The HUD's Use and "Switch back" sent no page-session id, so every Claude
    switch got a 400, and the failure was logged at DEBUG after the toast had
    already closed: the click did nothing the user could see."""
    sent = []

    def _refuse(url, method, payload, timeout=3.0, headers=None):
        sent.append((url, method, headers))
        body = io.BytesIO(b'{"error": {"message": "Account is disabled. Enable it first."}}')
        raise urllib.error.HTTPError(url, 400, "Bad Request", {}, body)

    monkeypatch.setattr(loopback, "send_json", _refuse)
    rt = _runtime()
    rt._handle_overlay_action("use_account", {"account_id": 7})

    [(url, method, headers)] = sent
    assert (url, method) == ("http://127.0.0.1:9999/api/auth/accounts/7/use", "POST")
    pattern = re.compile(r"^[A-Za-z0-9_-]{16,128}$")  # auth._ACTION_ID_PATTERN
    for name in ("X-Jacked-Action-Id", "X-Jacked-Operation-Id", "X-Jacked-Page-Session"):
        assert pattern.fullmatch(headers[name]), name
    assert rt._controller.notices == [("Switch failed", "Account is disabled. Enable it first.")]


def test_the_usage_tint_survives_the_trays_plain_icon():
    """The tray repaints its plain state icon (version check, restart); the
    cached tint key then said "already tinted" and the red tint stayed lost."""
    icon = _Icon()
    rt = _runtime(icon)
    rt.set_service_state("running")
    red = tint_tray_icon("red", update_available=False)
    rt.on_summary({"active": {"color": "red"}})
    assert icon.icon is red

    icon.icon = "plain running mark"  # what ServiceRunner._apply_icon paints
    rt.set_service_state("running")
    assert icon.icon is red


def test_the_tray_toggle_and_settings_are_one_mini_hud_switch(monkeypatch):
    """The tray item kept its own in-memory flag: with the setting off it still
    said "Hide Mini-HUD", and a hide from the tray was gone after a restart."""
    sent = []
    monkeypatch.setattr(loopback, "send_json", lambda url, method, payload, **kw: sent.append((url, method, payload)))
    rt = _runtime(_Icon())
    rt.on_summary({"overlay_enabled": False})
    assert rt.menu_toggle_label() == "Show Mini-HUD"

    done = threading.Event()
    monkeypatch.setattr(rt, "_get_icon", lambda: done.set())  # the last step of the save
    rt.toggle_overlay()
    assert done.wait(5)

    assert sent == [("http://127.0.0.1:9999/api/settings/desktop_overlay_enabled", "PUT", {"value": True})]
    assert rt.menu_toggle_label() == "Hide Mini-HUD"
    assert rt._controller.pushed[-1]["overlay_enabled"] is True


def test_a_failed_summary_read_tells_the_hud(monkeypatch):
    """The tooltip fed the HUD only on success, so with the server gone the
    pill kept its last numbers as if they were current."""
    def _down(url, timeout=2.0):
        raise OSError("connection refused")

    monkeypatch.setattr(loopback, "get_json", _down)
    rt = _runtime()
    tooltip = UsageTooltip(lambda: "http://127.0.0.1:9999", threading.Event(), lambda: None, listener=rt)
    tooltip.read()
    assert rt._controller.stale == 1
