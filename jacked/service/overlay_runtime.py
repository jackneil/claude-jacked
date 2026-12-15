"""Shared desktop overlay & usage-tinted tray runtime coordinator.

Keeps cached Pillow usage-tinted tray icons (green / amber / red) and bridges
``jacked.desktop_events`` into optional native desktop overlays (Windows Win32
overlay controller in Milestone 4) with clean shutdown and zero extra threads.
"""

from __future__ import annotations

import logging
import sys
from functools import lru_cache
from typing import Any, Callable, Optional

from PIL import ImageDraw

from jacked.service.icon import render_mark
from jacked.service.usage_tooltip import select_display_summary

logger = logging.getLogger(__name__)

_USAGE_TINT_RGBA = {
    "green": (52, 211, 153, 255),
    "yellow": (251, 191, 36, 255),
    "red": (248, 113, 113, 255),
    "default": (34, 197, 94, 255),
}


@lru_cache(maxsize=16)
def tint_tray_icon(color_key: Optional[str], *, update_available: bool = False):
    """Return a cached 64x64 usage-tinted arm icon with optional update badge."""
    fill = _USAGE_TINT_RGBA.get(color_key or "default", _USAGE_TINT_RGBA["default"])
    size = 64
    img = render_mark(fill, size).copy()
    if update_available:
        draw = ImageDraw.Draw(img)
        cx, cy, r = size - 13, 13, 10
        ring = r + 3
        draw.ellipse([cx - ring, cy - ring, cx + ring, cy + ring], fill=(255, 255, 255, 255))
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(59, 130, 246, 255))
    return img


class OverlayRuntime:
    """Lifecycle & event manager for usage-tinted tray icon and native HUD overlay."""

    def __init__(
        self,
        get_base_url: Callable[[], Optional[str]],
        get_icon: Callable[[], object],
        on_open_dashboard: Optional[Callable[[], None]] = None,
    ) -> None:
        self._get_base_url = get_base_url
        self._get_icon = get_icon
        self._on_open_dashboard = on_open_dashboard
        self._last_icon_key: Optional[tuple[Optional[str], bool]] = None
        self._last_color: Optional[str] = None
        self._update_available = False
        self._running_state = "starting"
        self._unsubscribe: Optional[Callable[[], None]] = None
        self._overlay_visible = True
        self._last_summary: Optional[dict] = None
        self._controller: Any = None

    def set_service_state(self, state: str, *, update_available: Optional[bool] = None) -> None:
        """Track tray service state (running/starting/stopped) and badge status."""
        self._running_state = state
        if update_available is not None:
            self._update_available = bool(update_available)
        if state == "running" and self._last_color in _USAGE_TINT_RGBA:
            self._apply_tinted_icon(self._last_color)

    def _apply_tinted_icon(self, color_key: Optional[str]) -> None:
        self._last_color = color_key
        if self._running_state != "running":
            return
        icon = self._get_icon()
        if icon is None:
            return
        key = (color_key, self._update_available)
        if key == self._last_icon_key:
            return
        self._last_icon_key = key
        try:
            icon.icon = tint_tray_icon(color_key, update_available=self._update_available)
        except Exception as exc:  # noqa: BLE001 - pystray may reject during shutdown
            logger.debug("Tray icon tint skipped (%s)", type(exc).__name__)

    def on_summary(self, data: dict) -> None:
        """Handle a fresh ``/api/menubar-summary`` payload."""
        self._last_summary = data
        summary = select_display_summary(data)
        color = summary.get("color") if isinstance(summary, dict) else None
        self._apply_tinted_icon(color if color in _USAGE_TINT_RGBA else "default")
        if self._controller is not None:
            try:
                self._controller.push_summary(data)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Overlay summary push failed (%s)", type(exc).__name__)

    def on_desktop_event(self, topic: str, payload: dict) -> None:
        """React to in-process ``desktop_events`` updates."""
        if topic in ("usage_poll_updated", "accounts_usage_changed", "credentials_changed", "settings_updated"):
            from jacked import usage_events

            usage_events.bump()
        if self._controller is not None:
            try:
                self._controller.on_desktop_event(topic, payload)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Overlay event dispatch failed (%s)", type(exc).__name__)

    def menu_toggle_label(self) -> str:
        """Label for the tray menu HUD visibility toggle."""
        return "Hide Mini-HUD" if self._overlay_visible else "Show Mini-HUD"

    def toggle_overlay(self) -> None:
        """Toggle native overlay visibility when available."""
        self._overlay_visible = not self._overlay_visible
        if self._controller is not None and hasattr(self._controller, "set_visible"):
            try:
                self._controller.set_visible(self._overlay_visible)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Overlay visibility toggle failed (%s)", type(exc).__name__)
        icon = self._get_icon()
        if icon is not None:
            try:
                icon.update_menu()
            except Exception:
                pass

    def _handle_overlay_action(self, action: str, payload: dict) -> None:
        """Execute 1-click flyout/toast actions against the local jacked server."""
        if action == "open_dashboard":
            if self._on_open_dashboard is not None:
                self._on_open_dashboard()
            return
        base = self._get_base_url()
        if not base:
            return
        import urllib.request

        path = None
        if action == "use_account" and payload.get("account_id") is not None:
            path = f"/api/auth/accounts/{int(payload['account_id'])}/use"
        elif action == "pause_30m":
            path = "/api/settings/swap-pause?minutes=30"
        elif action == "toggle_pause":
            paused = bool((self._last_summary or {}).get("auto_swap", {}).get("paused"))
            path = "/api/settings/swap-resume" if paused else "/api/settings/swap-pause?minutes=30"
        if path is None:
            return
        req = urllib.request.Request(base + path, data=b"", method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5):
                pass
            from jacked import usage_events

            usage_events.bump()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Overlay action HTTP call failed (%s)", type(exc).__name__)

    def _start_platform_controller(self) -> None:
        """Start the native Win32 Mini-HUD controller on Windows."""
        if sys.platform != "win32" or self._controller is not None:
            return
        try:
            from jacked.service.win_overlay import WinOverlayController

            self._controller = WinOverlayController(
                self._get_base_url, self._handle_overlay_action
            )
            self._controller.start()
        except Exception as exc:  # noqa: BLE001
            logger.debug("WinOverlayController start skipped (%s)", type(exc).__name__)
            self._controller = None

    def start(self) -> None:
        """Subscribe to ``desktop_events`` and start any platform HUD controller."""
        if self._unsubscribe is None:
            from jacked import desktop_events

            self._unsubscribe = desktop_events.subscribe(self.on_desktop_event)
        self._start_platform_controller()

    def stop(self) -> None:
        """Unsubscribe from events and stop any native HUD controller."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._controller is not None:
            try:
                self._controller.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Overlay stop failed (%s)", type(exc).__name__)
            self._controller = None
