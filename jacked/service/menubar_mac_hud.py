"""macOS AppKit HUD helpers: pill mode, panel hotkey, 4s toast, and panel bridge."""

from __future__ import annotations

import logging
import sys
import threading
from typing import Any, Callable, Optional

from jacked.service.pill_text import menubar_title
from jacked.service.usage_tooltip import select_display_summary

logger = logging.getLogger(__name__)

# A global monitor does not consume the key, so the chord also reaches the
# app in front: it must be one no app uses. Cmd+\ was VS Code's split editor
# and 1Password's autofill. The mirror of the Windows Ctrl+Alt+Shift+J.
HOTKEY_LABEL = "Ctrl+Option+Cmd+J"
_KVK_ANSI_J = 38
_SHIFT, _CONTROL, _OPTION, _COMMAND = 1 << 17, 1 << 18, 1 << 19, 1 << 20  # NSEventModifierFlag*
_HOTKEY_MODS = _CONTROL | _OPTION | _COMMAND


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


def _toast_panel(spec: dict[str, str]):
    """A borderless, non-activating top-right NSPanel showing *spec*, or None
    when there is no screen."""
    import AppKit  # type: ignore

    screen = AppKit.NSScreen.mainScreen()
    if screen is None:
        return None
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
    for text, frame, color, font in (
        (spec["title"], (14, 34, w - 28, 22), AppKit.NSColor.whiteColor(), AppKit.NSFont.boldSystemFontOfSize_(12.5)),
        (spec["subtitle"], (14, 12, w - 28, 18), AppKit.NSColor.lightGrayColor(), AppKit.NSFont.systemFontOfSize_(11.0)),
    ):
        label = AppKit.NSTextField.labelWithString_(text)
        label.setFrame_(AppKit.NSMakeRect(*frame))
        label.setTextColor_(color)
        label.setFont_(font)
        box.addSubview_(label)
    panel.setContentView_(box)
    return panel


def is_hud_hotkey_event(modifier_flags: int, keycode: int) -> bool:
    """True for exactly Ctrl+Option+Cmd+J (Caps Lock and the device bits aside).

    >>> is_hud_hotkey_event(_HOTKEY_MODS, 38), is_hud_hotkey_event(_HOTKEY_MODS | _SHIFT, 38)
    (True, False)
    >>> is_hud_hotkey_event(_COMMAND, 42), is_hud_hotkey_event(_COMMAND | _OPTION, 38)
    (False, False)
    """
    if int(keycode) != _KVK_ANSI_J:
        return False
    return int(modifier_flags) & (_SHIFT | _CONTROL | _OPTION | _COMMAND) == _HOTKEY_MODS


class MacHudCoordinator:
    """Native macOS HUD helper for the global panel hotkey, 4s toasts, and /panel actions."""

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
            except Exception as exc:  # noqa: BLE001 - the dashboard still opens
                logger.debug("Closing the panel popover failed (%s)", type(exc).__name__)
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
            from PyObjCTools import AppHelper  # type: ignore

            AppHelper.callAfter(self._present_toast, spec)
        except Exception as exc:  # noqa: BLE001 - no AppKit, no toast
            logger.warning("macOS toast unavailable (%s)", type(exc).__name__)

    def _present_toast(self, spec: dict[str, str]) -> None:
        """Show *spec* now, for 4 s (main thread)."""
        try:
            from PyObjCTools import AppHelper  # type: ignore

            self._close_toast_panel()
            panel = _toast_panel(spec)
            if panel is None:
                return
            panel.orderFrontRegardless()
            self._toast_panel = panel
            self._toast_timer = threading.Timer(4.0, lambda: AppHelper.callAfter(self._close_toast_panel))
            self._toast_timer.daemon = True
            self._toast_timer.start()
        except Exception as exc:  # noqa: BLE001 - a toast must never break the menu bar
            logger.warning("macOS toast present failed (%s)", type(exc).__name__)

    def _close_toast_panel(self) -> None:
        if self._toast_timer is not None:
            self._toast_timer.cancel()
            self._toast_timer = None
        if self._toast_panel is not None:
            try:
                self._toast_panel.orderOut_(None)
            except Exception as exc:  # noqa: BLE001 - the panel is dropped either way
                logger.debug("Closing the toast panel failed (%s)", type(exc).__name__)
            self._toast_panel = None

    def _install_key_monitor(self):
        """The global panel hotkey monitor, or None.

        A global monitor sees no key at all until the user grants jacked
        Accessibility access, and fails silently then: say so once.
        """
        try:
            import AppKit  # type: ignore

            def _on_key(event) -> None:
                try:
                    if is_hud_hotkey_event(event.modifierFlags(), event.keyCode()):
                        if self._on_toggle_panel is not None:
                            self._on_toggle_panel()
                except Exception as exc:  # noqa: BLE001 - the next key press tries again
                    logger.warning("%s panel toggle failed (%s)", HOTKEY_LABEL, type(exc).__name__)

            monitor = AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                AppKit.NSEventMaskKeyDown, _on_key
            )
        except Exception as exc:  # noqa: BLE001 - no AppKit, no hotkey
            logger.warning("macOS global %s monitor unavailable (%s)", HOTKEY_LABEL, type(exc).__name__)
            return None
        try:
            from ApplicationServices import AXIsProcessTrusted  # type: ignore

            if not AXIsProcessTrusted():
                logger.warning(
                    "%s needs Accessibility access: System Settings > Privacy & "
                    "Security > Accessibility, then allow jacked", HOTKEY_LABEL
                )
        except Exception as exc:  # noqa: BLE001 - the check is advice only
            logger.debug("Accessibility check unavailable (%s)", type(exc).__name__)
        return monitor

    def start(self) -> None:
        if self._unsubscribe is None:
            from jacked import desktop_events

            self._unsubscribe = desktop_events.subscribe(self.on_desktop_event)
        if sys.platform == "darwin" and self._monitor is None:
            self._monitor = self._install_key_monitor()

    def stop(self) -> None:
        """Release the event feed, the toast and the hotkey; never raises,
        because the menu bar's quit path releases the service ownership after it."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        try:
            self._close_toast_panel()
        except Exception as exc:  # noqa: BLE001 - see the docstring
            logger.warning("macOS toast close on quit failed (%s)", type(exc).__name__)
        if sys.platform == "darwin" and self._monitor is not None:
            try:
                import AppKit  # type: ignore

                AppKit.NSEvent.removeMonitor_(self._monitor)
            except Exception as exc:  # noqa: BLE001 - see the docstring
                logger.warning("Removing the %s monitor failed (%s)", HOTKEY_LABEL, type(exc).__name__)
            self._monitor = None
