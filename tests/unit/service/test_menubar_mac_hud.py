"""Cross-platform tests for macOS HUD coordinator, pill modes, and Cmd+\\ hotkey."""

from __future__ import annotations

from jacked import desktop_events
from jacked.service.menubar_mac_hud import (
    MacHudCoordinator,
    build_mac_toast_payload,
    format_mac_pill_title,
    is_cmd_backslash_event,
)
from jacked.service.win_overlay.toast_renderer import HIGH_SIGNAL_TOAST_TOPICS


def test_format_mac_pill_title_modes():
    data = {
        "pill_mode": "active",
        "active": {"provider": "claude", "five_hour": 38.0, "seven_day": 19.0, "color": "green"},
        "worst": {"provider": "codex", "five_hour": 92.0, "seven_day": 70.0, "color": "red"},
    }
    title_act, col_act, prov_act = format_mac_pill_title(data)
    assert title_act.startswith(" 38%") and col_act == "green" and prov_act == "claude"

    data["pill_mode"] = "worst"
    title_w, col_w, prov_w = format_mac_pill_title(data)
    assert title_w.startswith(" 92%") and col_w == "red" and prov_w == "codex"

    data["pill_mode"] = "icon"
    title_i, col_i, prov_i = format_mac_pill_title(data)
    assert title_i == "" and col_i == "green" and prov_i == "claude"

    title_empty, col_empty, _ = format_mac_pill_title({"pill_mode": "active", "active": None})
    assert title_empty == " -" and col_empty == "gray"


def test_is_cmd_backslash_event():
    cmd_mask = 1 << 20
    ctrl_mask = 1 << 18
    opt_mask = 1 << 19
    assert is_cmd_backslash_event(cmd_mask, 42) is True
    assert is_cmd_backslash_event(cmd_mask | ctrl_mask, 42) is False
    assert is_cmd_backslash_event(cmd_mask | opt_mask, 42) is False
    assert is_cmd_backslash_event(cmd_mask, 12) is False
    assert is_cmd_backslash_event(0, 42) is False


def test_build_mac_toast_payload_covers_high_signal_topics_with_no_em_dash():
    assert build_mac_toast_payload("usage_poll_updated", {}) is None
    for topic in sorted(HIGH_SIGNAL_TOAST_TOPICS):
        spec = build_mac_toast_payload(topic, {"to_label": "Backup", "reason": "threshold"})
        assert spec is not None
        assert "\u2014" not in spec["title"]
        assert "\u2014" not in spec["subtitle"]


def test_mac_hud_coordinator_open_dashboard_and_events(monkeypatch):
    # On a darwin runner start() would install a real system-wide key monitor
    # and the event below would queue a real NSPanel toast.
    monkeypatch.setattr(MacHudCoordinator, "_install_key_monitor", lambda self: None)
    monkeypatch.setattr(MacHudCoordinator, "_show_native_toast", lambda self, spec: None)
    opened = []
    closed = []
    hud = MacHudCoordinator(
        on_toggle_panel=lambda: None,
        on_open_dashboard=lambda: opened.append(True),
        alerts_enabled=False,
    )
    assert hud.handle_panel_message("show-menu", lambda: closed.append(True)) is False
    assert hud.handle_panel_message("open-dashboard", lambda: closed.append(True)) is True
    assert opened == [True] and closed == [True]

    before_subs = desktop_events.subscriber_count()
    hud.start()
    assert desktop_events.subscriber_count() == before_subs + 1
    try:
        desktop_events.publish("auto_swap_triggered", {"to_email": "b@x.com"})
        assert hud._last_toast is None  # alerts_enabled=False suppressed
        hud.push_summary({"alerts_enabled": True})
        desktop_events.publish("auto_swap_triggered", {"to_email": "b@x.com"})
        assert hud._last_toast is not None and "b@x.com" in hud._last_toast["title"]
    finally:
        hud.stop()
    assert desktop_events.subscriber_count() == before_subs
