"""macOS AppKit HUD helpers: pill mode, Cmd+\\ hotkey, 4s toast, and panel bridge."""

from __future__ import annotations

import logging
import sys
import threading
from typing import Any, Callable, Optional

from jacked.service.pill_text import menubar_title
from jacked.service.usage_tooltip import select_display_summary

logger = logging.getLogger(__name__)

_KVK_ANSI_BACKSLASH = 42
_CMD_FLAG_MASK = 1 << 20  # NSEventModifierFlagCommand
_DISALLOWED_MOD_MASK = (1 << 18) | (1 << 19)  # Control | Option


def format_mac_pill_title(data: Optional[dict]) -> tuple[str, str, str]:
    """Return ``(title, color, provider)`` honoring ``data['pill_mode']``."""
    summary = select_display_summary(data) if isinstance(data, dict) else None
    mode = (data or {}).get("pill_mode") or "active"
    color = (summary or {}).get("color") or "gray"
    provider = (summary or {}).get("provider") or "claude"
    if mode == "icon":
        return "", color, provider
    text = menubar_title(summary)
    return ((" " + text) if text else ""), color, provider


def build_mac_toast_payload(topic: str, payload: Optional[dict] = None) -> Optional[dict]:
    """Map high-signal desktop events to toast copy (shared with win_overlay)."""
    from jacked.service.win_overlay.toast_renderer import build_toast_spec

    spec = build_toast_spec(topic, payload)
    if spec is None:
        return None
    return {
        "topic": spec["topic"],
        "title": spec["title"],
        "subtitle": spec["subtitle"],
    }


def is_cmd_backslash_event(modifier_flags: int, keycode: int) -> bool:
    """Return True when key event represents ``Cmd+\\`` without Ctrl/Option."""
    if int(keycode) != _KVK_ANSI_BACKSLASH:
        return False
    flags = int(modifier_flags)
    return bool(flags & _CMD_FLAG_MASK) and not bool(flags & _DISALLOWED_MOD_MASK)


class MacHudCoordinator:
    """Native macOS HUD helper for global Cmd+\\ hotkey, 4s toasts, and /panel actions."""

    def __init__(
        self,
        on_toggle_panel: Optional[Callable[[], None]] = None,
        on_open_dashboard: Optional[Callable[[], None]] = None,
        *,
        alerts_enabled: bool = True,
    ) -> None:
        self._on_toggle_panel = on_toggle_panel
        self._on_open_dashboard = on_open_dashboard
        self._alerts_enabled = alerts_enabled
        self._unsubscribe: Optional[Callable[[], None]] = None
        self._monitor = None
        self._toast_panel = None
        self._toast_timer: Optional[threading.Timer] = None
        self._last_toast: Optional[dict[str, Any]] = None

    def push_summary(self, data: Optional[dict]) -> None:
        if isinstance(data, dict) and "alerts_enabled" in data:
            self._alerts_enabled = bool(data["alerts_enabled"])

    def handle_panel_message(self, body: Any, close_popover_fn: Optional[Callable[[], None]] = None) -> bool:
        """Handle custom ``jacked`` WKWebView messages. Return True if handled."""
        if body != "open-dashboard":
            return False
        if close_popover_fn is not None:
            try:
                close_popover_fn()
            except Exception:
                pass
        if self._on_open_dashboard is not None:
            self._on_open_dashboard()
        return True

    def on_desktop_event(self, topic: str, payload: dict) -> None:
        if not self._alerts_enabled:
            return
        spec = build_mac_toast_payload(topic, payload)
        if spec is None:
            return
        self._last_toast = spec
        if sys.platform == "darwin":
            self._show_native_toast(spec)

    def _show_native_toast(self, spec: dict[str, str]) -> None:
        """Render a brief borderless top-right NSPanel HUD toast on macOS."""
        try:
            import AppKit  # type: ignore
            from PyObjCTools import AppHelper  # type: ignore

            def _present():
                try:
                    self._close_toast_panel()
                    screen = AppKit.NSScreen.mainScreen()
                    if screen is None:
                        return
                    vf = screen.visibleFrame()
                    w, h = 320, 68
                    x = vf.origin.x + vf.size.width - w - 16
                    y = vf.origin.y + vf.size.height - h - 14
                    style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
                    panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                        AppKit.NSMakeRect(x, y, w, h), style, AppKit.NSBackingStoreBuffered, False
                    )
                    panel.setLevel_(AppKit.NSStatusWindowLevel)
                    panel.setOpaque_(False)
                    panel.setBackgroundColor_(AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.055, 0.067, 0.09, 0.94))
                    panel.setHidesOnDeactivate_(False)
                    box = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, w, h))
                    t_lbl = AppKit.NSTextField.labelWithString_(spec["title"])
                    t_lbl.setFrame_(AppKit.NSMakeRect(14, 34, w - 28, 22))
                    t_lbl.setTextColor_(AppKit.NSColor.whiteColor())
                    t_lbl.setFont_(AppKit.NSFont.boldSystemFontOfSize_(12.5))
                    s_lbl = AppKit.NSTextField.labelWithString_(spec["subtitle"])
                    s_lbl.setFrame_(AppKit.NSMakeRect(14, 12, w - 28, 18))
                    s_lbl.setTextColor_(AppKit.NSColor.lightGrayColor())
                    s_lbl.setFont_(AppKit.NSFont.systemFontOfSize_(11.0))
                    box.addSubview_(t_lbl)
                    box.addSubview_(s_lbl)
                    panel.setContentView_(box)
                    panel.orderFrontRegardless()
                    self._toast_panel = panel
                    if self._toast_timer is not None:
                        self._toast_timer.cancel()
                    self._toast_timer = threading.Timer(
                        4.0, lambda: AppHelper.callAfter(self._close_toast_panel)
                    )
                    self._toast_timer.daemon = True
                    self._toast_timer.start()
                except Exception as exc:
                    logger.debug("macOS toast present failed (%s)", type(exc).__name__)

            AppHelper.callAfter(_present)
        except Exception as exc:
            logger.debug("macOS toast unavailable (%s)", type(exc).__name__)

    def _close_toast_panel(self) -> None:
        if self._toast_timer is not None:
            self._toast_timer.cancel()
            self._toast_timer = None
        if self._toast_panel is not None:
            try:
                self._toast_panel.orderOut_(None)
            except Exception:
                pass
            self._toast_panel = None

    def start(self) -> None:
        if self._unsubscribe is None:
            from jacked import desktop_events

            self._unsubscribe = desktop_events.subscribe(self.on_desktop_event)
        if sys.platform != "darwin" or self._monitor is not None:
            return
        try:
            import AppKit  # type: ignore

            def _on_key(event) -> None:
                try:
                    if is_cmd_backslash_event(event.modifierFlags(), event.keyCode()):
                        if self._on_toggle_panel is not None:
                            self._on_toggle_panel()
                except Exception:
                    pass

            self._monitor = AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                AppKit.NSEventMaskKeyDown, _on_key
            )
        except Exception as exc:
            logger.debug("macOS global Cmd+\\ monitor unavailable (%s)", type(exc).__name__)

    def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._close_toast_panel()
        if sys.platform == "darwin" and self._monitor is not None:
            try:
                import AppKit  # type: ignore

                AppKit.NSEvent.removeMonitor_(self._monitor)
            except Exception:
                pass
            self._monitor = None
