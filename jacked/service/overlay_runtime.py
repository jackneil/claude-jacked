"""Usage-tinted tray icon and the bridge to the native desktop overlays.

Keeps cached Pillow usage-tinted tray icons (green / amber / red), feeds the
Windows Mini-HUD controller (``jacked.service.win_overlay``) with the menu-bar
summary and ``jacked.desktop_events``, and runs the HUD's one-click actions
against this machine's jacked service. The Win32 controller runs its own
message-loop thread; this module adds none.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import urllib.error
import uuid
from functools import lru_cache
from typing import Any, Callable, Optional

from PIL import ImageDraw

from jacked.service import loopback
from jacked.service.icon import render_mark
from jacked.service.usage_tooltip import select_display_summary

logger = logging.getLogger(__name__)

_USAGE_TINT_RGBA = {
    "green": (52, 211, 153, 255),
    "yellow": (251, 191, 36, 255),
    "red": (248, 113, 113, 255),
    "default": (34, 197, 94, 255),
}
# A Claude switch can wait on the credential store (a Keychain prompt, the
# switch lease); the dashboard polls past its own 10 s, the HUD just waits.
_ACTION_TIMEOUT_S = 30.0
# One page session for every HUD switch of this process, like a dashboard tab.
_PAGE_SESSION = "hud-" + uuid.uuid4().hex
_OVERLAY_SETTING = "desktop_overlay_enabled"
_NOT_READY = "The jacked service is not ready yet. Try again in a moment."
_UNREACHABLE = "jacked could not reach its own service."
_REFUSAL_TITLES = {
    "use_account": "Switch failed",
    "toggle_overlay": "Mini-HUD setting not saved",
}
# A refusal code whose server message is engine detail, and the words that
# say the fix. The dashboard's longer notice for the same code is
# CC_REAUTH_REQUIRED_NOTICE in utils.js.
_REFUSAL_FIXES = {
    "CC_REAUTH_REQUIRED": (
        "Try again shortly. If it fails again, authorize its Claude Code "
        "token in the dashboard account menu."
    ),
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


def action_request(action: str, payload: dict, summary: Optional[dict]) -> Optional[tuple[str, dict]]:
    """``(path, headers)`` of the POST behind a HUD action, or None.

    An account switch carries the ids the dashboard's own switch sends: the
    server refuses a Claude switch without a page-session id, and a fresh
    action id per click makes a retried click safe.

    >>> path, headers = action_request("use_account", {"account_id": 7}, None)
    >>> path, sorted(headers)
    ('/api/auth/accounts/7/use', ['X-Jacked-Action-Id', 'X-Jacked-Operation-Id', 'X-Jacked-Page-Session'])
    >>> action_request("toggle_pause", {}, {"auto_swap": {"paused": True}})
    ('/api/settings/swap-resume', {})
    >>> action_request("toggle_pause", {}, None)
    ('/api/settings/swap-pause?minutes=30', {})
    >>> action_request("use_account", {}, None) is None, action_request("bogus", {}, None) is None
    (True, True)
    """
    if action == "use_account":
        if payload.get("account_id") is None:
            return None
        headers = {
            "X-Jacked-Action-Id": uuid.uuid4().hex,
            "X-Jacked-Operation-Id": uuid.uuid4().hex,
            "X-Jacked-Page-Session": _PAGE_SESSION,
        }
        return f"/api/auth/accounts/{int(payload['account_id'])}/use", headers
    if action == "pause_30m":
        return "/api/settings/swap-pause?minutes=30", {}
    if action == "toggle_pause":
        paused = bool(((summary or {}).get("auto_swap") or {}).get("paused"))
        return ("/api/settings/swap-resume" if paused else "/api/settings/swap-pause?minutes=30"), {}
    return None


def refusal_message(exc: urllib.error.HTTPError) -> str:
    """The server's own notice in a refused HUD action, or the HTTP status.

    >>> import io
    >>> def refused(body):
    ...     return urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(body))
    >>> refusal_message(refused(b'{"error": {"message": "Locked for remote access."}}'))
    'Locked for remote access.'
    >>> refusal_message(refused(b'{"status": "interactive_required", "message": "Approve the prompt."}'))
    'Approve the prompt.'
    >>> refusal_message(refused(b'not json'))
    'The jacked service answered HTTP 403.'
    >>> refusal_message(refused(b'{"code": "CC_REAUTH_REQUIRED", "message": "not publishing a null token"}'))[:17]
    'Try again shortly'
    """
    try:
        body = json.loads(exc.read(loopback.MAX_BODY_BYTES) or b"{}")
    except (OSError, ValueError):
        body = {}
    if isinstance(body, dict):
        if body.get("code") in _REFUSAL_FIXES:
            return _REFUSAL_FIXES[body["code"]]
        error = body.get("error")
        message = (error.get("message") if isinstance(error, dict) else None) or body.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return f"The jacked service answered HTTP {exc.code}."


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
        self._last_summary: Optional[dict] = None
        self._controller: Any = None
        self._failing: set[str] = set()

    def _note_failure(self, what: str, exc: BaseException) -> None:
        """WARNING once per failure kind, DEBUG while it repeats."""
        level = logging.DEBUG if what in self._failing else logging.WARNING
        self._failing.add(what)
        logger.log(level, "Desktop overlay: %s failed (%s)", what, type(exc).__name__)

    def set_service_state(self, state: str, *, update_available: Optional[bool] = None) -> None:
        """Track tray service state (running/starting/stopped) and badge status.

        The tray paints its plain state icon first, so the cached tint key no
        longer says what is on screen: forget it, or the usage tint stays lost
        until the color class changes.
        """
        self._running_state = state
        if update_available is not None:
            self._update_available = bool(update_available)
        self._last_icon_key = None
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
        self._push_to_controller(data)

    def on_unavailable(self) -> None:
        """The summary did not read: the HUD shows its numbers as stale, and
        the tray icon drops its usage tint (the tooltip says "unavailable")."""
        self._apply_tinted_icon("default")
        if self._controller is None:
            return
        try:
            self._controller.mark_stale()
        except Exception as exc:  # noqa: BLE001 - the tray must keep running
            self._note_failure("marking the HUD stale", exc)

    def _push_to_controller(self, data: dict) -> None:
        if self._controller is None:
            return
        try:
            self._controller.push_summary(data)
            self._failing.discard("the summary push")
        except Exception as exc:  # noqa: BLE001 - the tray must keep running
            self._note_failure("the summary push", exc)

    def on_desktop_event(self, topic: str, payload: dict) -> None:
        """React to in-process ``desktop_events`` updates."""
        if topic in ("usage_poll_updated", "accounts_usage_changed", "credentials_changed", "settings_updated"):
            from jacked import usage_events

            usage_events.bump()
        if self._controller is not None:
            try:
                self._controller.on_desktop_event(topic, payload)
            except Exception as exc:  # noqa: BLE001 - one bad event must not stop the next
                self._note_failure("an event dispatch", exc)

    def _overlay_enabled(self) -> bool:
        return (self._last_summary or {}).get("overlay_enabled", True) is not False

    def menu_toggle_label(self) -> str:
        """Label for the tray menu HUD visibility toggle."""
        return "Hide Mini-HUD" if self._overlay_enabled() else "Show Mini-HUD"

    def toggle_overlay(self) -> None:
        """Flip the saved Mini-HUD setting: one switch with Settings > Appearance."""
        threading.Thread(
            target=self._save_overlay_enabled, args=(not self._overlay_enabled(),),
            name="jacked-hud-toggle", daemon=True,
        ).start()

    def _save_overlay_enabled(self, enabled: bool) -> None:
        base = self._get_base_url()
        if not base:
            logger.warning("Mini-HUD toggle skipped: the jacked service is not ready")
            self._report_refusal("toggle_overlay", _NOT_READY)
            return
        try:
            loopback.send_json(f"{base}/api/settings/{_OVERLAY_SETTING}", "PUT", {"value": enabled})
        except urllib.error.HTTPError as exc:
            logger.warning("Desktop overlay: saving the Mini-HUD setting refused (HTTP %s)", exc.code)
            self._report_refusal("toggle_overlay", refusal_message(exc))
            return
        except Exception as exc:  # noqa: BLE001 - reported, the menu keeps the old label
            self._note_failure("saving the Mini-HUD setting", exc)
            self._report_refusal("toggle_overlay", _UNREACHABLE)
            return
        self.on_summary({**(self._last_summary or {}), "overlay_enabled": enabled})
        icon = self._get_icon()
        if icon is not None:
            try:
                icon.update_menu()
            except Exception as exc:  # noqa: BLE001 - the label refreshes on the next open
                logger.debug("Tray menu refresh skipped (%s)", type(exc).__name__)

    def _handle_overlay_action(self, action: str, payload: dict) -> None:
        """Run a 1-click flyout/toast action against the local jacked server."""
        if action == "open_dashboard":
            if self._on_open_dashboard is not None:
                self._on_open_dashboard()
            return
        request = action_request(action, payload, self._last_summary)
        if request is None:
            return
        base = self._get_base_url()
        if not base:
            self._report_refusal(action, _NOT_READY)
            return
        path, headers = request
        try:
            loopback.send_json(base + path, "POST", None, timeout=_ACTION_TIMEOUT_S, headers=headers)
        except urllib.error.HTTPError as exc:
            logger.warning("Desktop overlay: %s refused (HTTP %s)", action, exc.code)
            self._report_refusal(action, refusal_message(exc))
            return
        except Exception as exc:  # noqa: BLE001 - the user still gets a notice
            logger.warning("Desktop overlay: %s failed (%s)", action, type(exc).__name__)
            self._report_refusal(action, _UNREACHABLE)
            return
        from jacked import usage_events

        usage_events.bump()

    def _report_refusal(self, action: str, message: str) -> None:
        title = _REFUSAL_TITLES.get(action, "Auto-swap change failed")
        if self._controller is not None:
            try:
                self._controller.show_notice(title, message)
            except Exception as exc:  # noqa: BLE001 - already logged above
                logger.debug("Overlay notice skipped (%s)", type(exc).__name__)

    def has_hud(self) -> bool:
        """True where a native Mini-HUD exists (Windows)."""
        return sys.platform == "win32"

    def _start_platform_controller(self) -> None:
        """Start the native Win32 Mini-HUD controller on Windows."""
        if not self.has_hud() or self._controller is not None:
            return
        try:
            from jacked.service.win_overlay import WinOverlayController

            self._controller = WinOverlayController(self._handle_overlay_action)
            self._controller.start()
        except Exception as exc:  # noqa: BLE001 - the tray runs without a HUD
            self._note_failure("starting the Mini-HUD", exc)
            self._controller = None
            return
        if self._last_summary is not None:
            self._push_to_controller(self._last_summary)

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
            except Exception as exc:  # noqa: BLE001 - shutdown goes on
                self._note_failure("stopping the Mini-HUD", exc)
            self._controller = None
