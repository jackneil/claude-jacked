"""Controller and geometry tests for win_overlay (cross-platform)."""

from __future__ import annotations

from jacked.service.win_overlay.controller import WinOverlayController
from jacked.service.win_overlay.win32_api import (
    clamp_and_snap_position,
    compute_flyout_position,
    compute_toast_position,
    load_saved_position,
    save_position,
)


def test_clamp_and_snap_position_handles_offscreen_and_edges():
    work = (0, 0, 1920, 1040)
    # Offscreen clamps inside work area
    assert clamp_and_snap_position(-500, -200, 140, 30, work, snap_px=0, margin=12) == (0, 0)
    assert clamp_and_snap_position(5000, 5000, 140, 30, work, snap_px=0, margin=12) == (1780, 1010)
    # Near bottom-right snaps cleanly within 16px
    assert clamp_and_snap_position(1760, 992, 140, 30, work, snap_px=16, margin=12) == (1768, 998)


def test_compute_flyout_and_toast_positions_stay_in_work_area():
    work = (0, 0, 1920, 1040)
    fx, fy = compute_flyout_position((1750, 990, 140, 30), 348, 280, work)
    assert 0 <= fx <= 1920 - 348
    assert 0 <= fy < 990  # opens upward above pill

    # Pill near top -> flyout opens downward below pill
    fx2, fy2 = compute_flyout_position((1750, 12, 140, 30), 348, 280, work)
    assert fy2 >= 42 and fy2 + 280 <= 1040
    assert fx2 <= 1920 - 348

    tx, ty = compute_toast_position(332, 96, work)
    assert 0 <= tx <= 1920 - 332 and 0 <= ty <= 1040 - 96


def test_save_and_load_position_roundtrip(tmp_path):
    pos_file = tmp_path / "pos.json"
    assert load_saved_position(pos_file) is None
    save_position(1234, 567, pos_file)
    assert load_saved_position(pos_file) == (1234, 567)


def test_the_hud_hotkey_is_one_no_program_uses_and_settings_names_it(monkeypatch):
    """A registered hotkey takes its chord from every program. Ctrl+Shift+J
    took Chrome's DevTools console. The chord and the Settings copy live in
    two languages, so only this test sees them drift apart."""
    from pathlib import Path
    from types import SimpleNamespace

    from jacked.service.win_overlay import hud_messages
    from jacked.service.win_overlay.win32_api import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, VK_J

    calls = []
    monkeypatch.setattr(hud_messages, "_user32", lambda: SimpleNamespace(
        RegisterHotKey=lambda *a: calls.append(a) or 1))
    ctrl = WinOverlayController(lambda *_: None)
    ctrl._pill_win = SimpleNamespace(hwnd=5)
    ctrl._sync_hotkey(True)

    assert calls == [(5, hud_messages.HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_J)]
    copy = Path(hud_messages.__file__).parents[2] / "data" / "web" / "js" / "components" / "appearance-controls.js"
    assert hud_messages.HOTKEY_LABEL in copy.read_text(encoding="utf-8")


def test_a_refused_click_gets_a_notice_even_with_alerts_off(monkeypatch):
    """The notice answers the user's own click: alerts off silences event
    toasts, not the one saying the switch did not go through."""
    from types import SimpleNamespace

    from jacked.service.win_overlay import hud_messages
    from jacked.service.win_overlay.toast_renderer import build_toast_spec

    monkeypatch.setattr(hud_messages, "_user32", lambda: SimpleNamespace(SetTimer=lambda *a: 1))
    ctrl = WinOverlayController(lambda *_: None, alerts_enabled=False)

    ctrl._pending_toast = build_toast_spec("auto_swap_triggered", {"to_email": "b@x.com"})
    ctrl._on_show_toast(0, 0)
    assert ctrl._toast_spec is None  # an event toast, alerts off: silent

    ctrl.show_notice("Switch failed", "Locked for remote access.")
    ctrl._on_show_toast(0, 0)
    assert ctrl._toast_spec["subtitle"] == "Locked for remote access."


def test_a_failed_read_marks_the_last_numbers_stale_once():
    ctrl = WinOverlayController(lambda *_: None)
    ctrl.mark_stale()
    assert ctrl._current_summary() == {}  # nothing shown yet, nothing to mark
    ctrl.push_summary({"active": {"five_hour": 40.0}, "overlay_enabled": True})
    ctrl.mark_stale()
    assert ctrl._current_summary()["stale"] is True
    ctrl.push_summary({"active": {"five_hour": 41.0}})
    assert "stale" not in ctrl._current_summary()


def test_controller_suppresses_toasts_when_alerts_disabled():
    ctrl = WinOverlayController(lambda *_: None, alerts_enabled=False)
    ctrl.on_desktop_event("auto_swap_triggered", {"to_email": "b@x.com"})
    assert ctrl._pending_toast is None

    ctrl.push_summary({"alerts_enabled": True, "overlay_enabled": True})
    ctrl.on_desktop_event("usage_poll_updated", {})
    assert ctrl._pending_toast is None  # low-signal topic ignored

    ctrl.on_desktop_event("auto_swap_triggered", {"to_email": "b@x.com"})
    assert ctrl._pending_toast is not None
    assert ctrl._pending_toast["title"] == "Auto-swapped to b@x.com"
