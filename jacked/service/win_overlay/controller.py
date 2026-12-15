"""Win32 HUD controller driving the Mini-HUD pill, click flyout, and 4s toasts.

The thread-safe half: the calls the tray makes from its own threads (start,
stop, push_summary, mark_stale, show_notice, on_desktop_event) and the GUI
thread's message loop. Each call stores state under a lock and posts a
message; the windows and their messages live in ``hud_messages``.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from jacked.service.win_overlay.hud_messages import WM_SHOW_TOAST, WM_SYNC_SUMMARY, HudMessages
from jacked.service.win_overlay.toast_renderer import build_toast_spec, notice_spec
from jacked.service.win_overlay.win32_api import IS_WINDOWS

logger = logging.getLogger(__name__)


class WinOverlayController(HudMessages):
    """Dedicated single-thread Win32 GUI pump (0% idle CPU, zero focus theft)."""

    def __init__(
        self,
        on_action: Callable[[str, dict[str, Any]], None],
        *,
        alerts_enabled: bool = True,
    ) -> None:
        self._on_action = on_action
        # The saved Mini-HUD switch. The pill still waits for the first
        # summary, which carries the real value.
        self._enabled = True
        self._alerts_enabled = alerts_enabled
        self._state_lock = threading.Lock()
        self._summary: dict[str, Any] = {}
        self._has_summary = False
        self._pending_toast: Optional[dict[str, Any]] = None
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready = threading.Event()
        self._stopping = False
        self._init_gui_state()

    def start(self) -> None:
        """Start the Win32 overlay pump thread (no-op on non-Windows)."""
        if not IS_WINDOWS or self._thread is not None:
            return
        self._stopping = False
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_pump, name="jacked-win-overlay", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=3.0):
            logger.warning("Mini-HUD: the overlay thread did not come up within 3 s")

    def stop(self) -> None:
        """Shut down the Win32 overlay thread cleanly."""
        self._stopping = True
        if IS_WINDOWS and self._pill_win and self._pill_win.hwnd:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id or 0, 0x0012, 0, 0)  # WM_QUIT
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def push_summary(self, summary: dict[str, Any]) -> None:
        """Update cached summary data and schedule a coalesced redraw."""
        with self._state_lock:
            self._summary = dict(summary or {})
            self._has_summary = True
            if "overlay_enabled" in self._summary:
                self._enabled = bool(self._summary["overlay_enabled"])
            if "alerts_enabled" in self._summary:
                self._alerts_enabled = bool(self._summary["alerts_enabled"])
        self._post(WM_SYNC_SUMMARY)

    def mark_stale(self) -> None:
        """The summary stopped reading: show the last numbers as stale, not current."""
        with self._state_lock:
            if not self._summary or self._summary.get("stale"):
                return
            self._summary = {**self._summary, "stale": True}
        self._post(WM_SYNC_SUMMARY)

    def show_notice(self, title: str, message: str) -> None:
        """Show a corner notice for a HUD action that did not go through."""
        with self._state_lock:
            self._pending_toast = notice_spec(title, message)
        self._post(WM_SHOW_TOAST)

    def on_desktop_event(self, topic: str, payload: dict[str, Any]) -> None:
        """Handle in-process ``desktop_events`` notification."""
        if not self._alerts_enabled:
            return
        spec = build_toast_spec(topic, payload, active_ids=self._active_account_ids())
        if spec is None:
            return
        with self._state_lock:
            self._pending_toast = spec
        self._post(WM_SHOW_TOAST)

    def _active_account_ids(self) -> frozenset:
        accounts = self._current_summary().get("accounts") or []
        return frozenset(
            a.get("id") for a in accounts if isinstance(a, dict) and a.get("is_active_account")
        )

    def _current_summary(self) -> dict[str, Any]:
        with self._state_lock:
            return dict(self._summary)

    def _post(self, msg: int) -> None:
        if not IS_WINDOWS or self._stopping:
            return
        hwnd = self._pill_win.hwnd if self._pill_win else None
        if hwnd:
            import ctypes

            ctypes.windll.user32.PostMessageW(hwnd, msg, 0, 0)

    def _run_pump(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        try:
            # A summary that arrived before the windows existed was not
            # posted anywhere; creating the windows applies it.
            self._create_windows()
        except Exception as exc:  # noqa: BLE001 - the tray runs on without a HUD
            logger.warning("WinOverlay failed to initialize (%s)", type(exc).__name__)
            self._ready.set()
            return

        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._destroy_windows()
