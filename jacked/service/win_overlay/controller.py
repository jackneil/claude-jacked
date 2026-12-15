"""Win32 HUD controller driving the Mini-HUD pill, click flyout, and 4s toasts."""

from __future__ import annotations

import logging
import sys
import threading
import time
from typing import Any, Callable, Optional

from jacked.service.win_overlay.flyout_renderer import render_flyout
from jacked.service.win_overlay.pill_renderer import render_pill
from jacked.service.win_overlay.theme import HitRect, hit_test
from jacked.service.win_overlay.toast_renderer import build_toast_spec, render_toast
from jacked.service.win_overlay.win32_api import (
    IS_WINDOWS,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    VK_J,
    WM_APP,
    WM_DESTROY,
    WM_HOTKEY,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MOUSELEAVE,
    WM_MOUSEMOVE,
    WM_TIMER,
    clamp_and_snap_position,
    compute_flyout_position,
    compute_toast_position,
    default_pill_position,
    get_window_dpi_scale,
    get_work_area,
    load_saved_position,
    save_position,
)

logger = logging.getLogger(__name__)

_WM_SYNC_SUMMARY = WM_APP + 1
_WM_SHOW_TOAST = WM_APP + 2
_WM_SET_VISIBLE = WM_APP + 3
_HOTKEY_ID = 1
_TIMER_IDLE_DIM = 1
_TIMER_TOAST = 2
_TIMER_OUTSIDE = 3
_IDLE_DIM_MS = 6000
_TOAST_DURATION_S = 4.0
_DRAG_THRESHOLD_PX = 5


class WinOverlayController:
    """Dedicated single-thread Win32 GUI pump (0% idle CPU, zero focus theft)."""

    def __init__(
        self,
        get_base_url: Callable[[], Optional[str]],
        on_action: Callable[[str, dict[str, Any]], None],
        *,
        enabled: bool = True,
        alerts_enabled: bool = True,
    ) -> None:
        self._get_base_url = get_base_url
        self._on_action = on_action
        self._enabled = enabled
        self._alerts_enabled = alerts_enabled
        self._state_lock = threading.Lock()
        self._summary: dict[str, Any] = {}
        self._pending_toast: Optional[dict[str, Any]] = None
        self._visible_req = enabled
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready = threading.Event()
        self._stopping = False

        # GUI-thread state
        self._pill_win = None
        self._flyout_win = None
        self._toast_win = None
        self._scale = 1.0
        self._pill_hovered = False
        self._pill_dimmed = False
        self._flyout_open = False
        self._flyout_hover: Optional[str] = None
        self._flyout_hits: list[HitRect] = []
        self._toast_spec: Optional[dict[str, Any]] = None
        self._toast_hits: list[HitRect] = []
        self._toast_hover: Optional[str] = None
        self._toast_started_at = 0.0
        self._toast_paused = False
        self._dragging = False
        self._drag_moved = False
        self._drag_start_cursor = (0, 0)
        self._drag_start_pos = (0, 0)

    def start(self) -> None:
        """Start the Win32 overlay pump thread (no-op on non-Windows)."""
        if not IS_WINDOWS or self._thread is not None:
            return
        self._stopping = False
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_pump, name="jacked-win-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def stop(self) -> None:
        """Shut down the Win32 overlay thread cleanly."""
        self._stopping = True
        if IS_WINDOWS and self._pill_win and self._pill_win.hwnd:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id or 0, 0x0012, 0, 0)  # WM_QUIT
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def set_visible(self, visible: bool) -> None:
        with self._state_lock:
            self._visible_req = bool(visible)
        self._post(_WM_SET_VISIBLE)

    def push_summary(self, summary: dict[str, Any]) -> None:
        """Update cached summary data and schedule a coalesced redraw."""
        with self._state_lock:
            self._summary = dict(summary or {})
            if "overlay_enabled" in self._summary:
                self._enabled = bool(self._summary["overlay_enabled"])
            if "alerts_enabled" in self._summary:
                self._alerts_enabled = bool(self._summary["alerts_enabled"])
        self._post(_WM_SYNC_SUMMARY)

    def on_desktop_event(self, topic: str, payload: dict[str, Any]) -> None:
        """Handle in-process ``desktop_events`` notification."""
        if not self._alerts_enabled:
            return
        spec = build_toast_spec(topic, payload)
        if spec is None:
            return
        with self._state_lock:
            self._pending_toast = spec
        self._post(_WM_SHOW_TOAST)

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
        from jacked.service.win_overlay.win32_api import LayeredWindow

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        self._pill_win = LayeredWindow("JackedHudPill", self._on_pill_msg)
        self._flyout_win = LayeredWindow("JackedHudFlyout", self._on_flyout_msg)
        self._toast_win = LayeredWindow("JackedHudToast", self._on_toast_msg)
        try:
            pill_hwnd = self._pill_win.create()
            self._flyout_win.create()
            self._toast_win.create()
            self._scale = get_window_dpi_scale(pill_hwnd)
            user32.RegisterHotKey(pill_hwnd, _HOTKEY_ID, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_J)
            self._render_and_position_pill(initial=True)
            if self._enabled and self._visible_req:
                self._pill_win.show()
                user32.SetTimer(pill_hwnd, _TIMER_IDLE_DIM, _IDLE_DIM_MS, None)
        except Exception as exc:
            logger.warning("WinOverlay failed to initialize (%s)", type(exc).__name__)
            self._ready.set()
            return

        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        try:
            if self._pill_win and self._pill_win.hwnd:
                user32.UnregisterHotKey(self._pill_win.hwnd, _HOTKEY_ID)
        except Exception:
            pass
        for win in (self._toast_win, self._flyout_win, self._pill_win):
            if win:
                win.destroy()

    def _current_summary(self) -> dict[str, Any]:
        with self._state_lock:
            return dict(self._summary)

    def _render_and_position_pill(self, *, initial: bool = False) -> None:
        if not self._pill_win:
            return
        img, _ = render_pill(
            self._current_summary(),
            scale=self._scale,
            hovered=self._pill_hovered,
            dimmed=self._pill_dimmed,
        )
        work = get_work_area()
        w, h = img.size
        if initial:
            saved = load_saved_position()
            if saved is not None:
                px, py = clamp_and_snap_position(saved[0], saved[1], w, h, work)
            else:
                px, py = default_pill_position(w, h, work)
            self._pill_win.update_image(img, px, py)
        else:
            px, py = clamp_and_snap_position(self._pill_win.x, self._pill_win.y, w, h, work)
            self._pill_win.update_image(img, px, py)

    def _render_flyout_panel(self) -> None:
        if not self._flyout_win or not self._pill_win or not self._flyout_open:
            return
        img, self._flyout_hits = render_flyout(
            self._current_summary(), scale=self._scale, hovered_action=self._flyout_hover
        )
        fw, fh = img.size
        fx, fy = compute_flyout_position(
            (self._pill_win.x, self._pill_win.y, self._pill_win.w, self._pill_win.h),
            fw, fh, get_work_area(),
        )
        self._flyout_win.update_image(img, fx, fy)
        self._flyout_win.show()

    def _toggle_flyout(self) -> None:
        import ctypes

        self._flyout_open = not self._flyout_open
        if self._flyout_open:
            self._pill_dimmed = False
            self._render_and_position_pill()
            self._render_flyout_panel()
            if self._pill_win and self._pill_win.hwnd:
                ctypes.windll.user32.SetTimer(self._pill_win.hwnd, _TIMER_OUTSIDE, 150, None)
        else:
            if self._flyout_win:
                self._flyout_win.hide()
            if self._pill_win and self._pill_win.hwnd:
                ctypes.windll.user32.KillTimer(self._pill_win.hwnd, _TIMER_OUTSIDE)

    def _dispatch_action(self, action: str, payload: dict[str, Any]) -> None:
        if action == "close":
            self._toggle_flyout()
            return
        if action == "dismiss_toast":
            self._hide_toast()
            return
        if action == "open_panel":
            self._hide_toast()
            if not self._flyout_open:
                self._toggle_flyout()
            return
        if action in ("use_account", "toggle_pause", "pause_30m", "open_dashboard"):
            if action in ("pause_30m", "use_account"):
                self._hide_toast()
            threading.Thread(
                target=self._run_action_safe, args=(action, payload), daemon=True
            ).start()

    def _run_action_safe(self, action: str, payload: dict[str, Any]) -> None:
        try:
            self._on_action(action, payload)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Overlay action failed (%s)", type(exc).__name__)

    def _hide_toast(self) -> None:
        import ctypes

        self._toast_spec = None
        if self._toast_win:
            self._toast_win.hide()
        if self._pill_win and self._pill_win.hwnd:
            ctypes.windll.user32.KillTimer(self._pill_win.hwnd, _TIMER_TOAST)

    def _render_toast_window(self) -> None:
        if not self._toast_spec or not self._toast_win:
            return
        elapsed = time.monotonic() - self._toast_started_at
        rem = 1.0 if self._toast_paused else max(0.0, 1.0 - elapsed / _TOAST_DURATION_S)
        img, self._toast_hits = render_toast(
            self._toast_spec, progress=rem, scale=self._scale, hovered_action=self._toast_hover
        )
        tx, ty = compute_toast_position(img.size[0], img.size[1], get_work_area())
        self._toast_win.update_image(img, tx, ty)
        self._toast_win.show()

    def _on_pill_msg(self, hwnd: int, msg: int, wparam: int, lparam: int) -> Optional[int]:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        if msg == _WM_SYNC_SUMMARY:
            if not (self._enabled and self._visible_req):
                if self._pill_win:
                    self._pill_win.hide()
                if self._flyout_open:
                    self._toggle_flyout()
                return 0
            if self._pill_win and not self._pill_win.visible:
                self._pill_win.show()
            self._render_and_position_pill()
            if self._flyout_open:
                self._render_flyout_panel()
            return 0
        if msg == _WM_SET_VISIBLE:
            if self._visible_req and self._enabled:
                self._render_and_position_pill()
                if self._pill_win:
                    self._pill_win.show()
            else:
                if self._flyout_open:
                    self._toggle_flyout()
                if self._pill_win:
                    self._pill_win.hide()
            return 0
        if msg == _WM_SHOW_TOAST:
            with self._state_lock:
                spec = self._pending_toast
                self._pending_toast = None
            if spec and self._alerts_enabled:
                self._toast_spec = spec
                self._toast_started_at = time.monotonic()
                self._toast_paused = False
                self._render_toast_window()
                user32.SetTimer(hwnd, _TIMER_TOAST, 80, None)
            return 0
        if msg == WM_HOTKEY and wparam == _HOTKEY_ID:
            if self._enabled:
                self._toggle_flyout()
            return 0
        if msg == WM_TIMER:
            if wparam == _TIMER_IDLE_DIM and not self._pill_hovered and not self._flyout_open:
                self._pill_dimmed = True
                self._render_and_position_pill()
            elif wparam == _TIMER_TOAST and self._toast_spec:
                if not self._toast_paused and (time.monotonic() - self._toast_started_at) >= _TOAST_DURATION_S:
                    self._hide_toast()
                elif not self._toast_paused:
                    self._render_toast_window()
            elif wparam == _TIMER_OUTSIDE and self._flyout_open:
                # Dismiss if mouse button clicked outside both pill and flyout
                if (user32.GetAsyncKeyState(0x01) & 0x8000) and not self._dragging:
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    if not self._point_in_hud(pt.x, pt.y):
                        self._toggle_flyout()
            return 0
        if msg == WM_LBUTTONDOWN:
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            self._dragging = True
            self._drag_moved = False
            self._drag_start_cursor = (pt.x, pt.y)
            self._drag_start_pos = (self._pill_win.x, self._pill_win.y)
            user32.SetCapture(hwnd)
            return 0
        if msg == WM_MOUSEMOVE:
            if not self._pill_hovered:
                self._pill_hovered = True
                self._pill_dimmed = False
                self._pill_win.track_mouse_leave()
                self._render_and_position_pill()
                user32.SetTimer(hwnd, _TIMER_IDLE_DIM, _IDLE_DIM_MS, None)
            if self._dragging and self._pill_win:
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                dx = pt.x - self._drag_start_cursor[0]
                dy = pt.y - self._drag_start_cursor[1]
                if abs(dx) >= _DRAG_THRESHOLD_PX or abs(dy) >= _DRAG_THRESHOLD_PX:
                    self._drag_moved = True
                nx, ny = clamp_and_snap_position(
                    self._drag_start_pos[0] + dx, self._drag_start_pos[1] + dy,
                    self._pill_win.w, self._pill_win.h, get_work_area(),
                )
                img, _ = render_pill(self._current_summary(), scale=self._scale, hovered=True, dimmed=False)
                self._pill_win.update_image(img, nx, ny)
                if self._flyout_open:
                    self._render_flyout_panel()
            return 0
        if msg == WM_LBUTTONUP and self._dragging:
            self._dragging = False
            user32.ReleaseCapture()
            if self._drag_moved and self._pill_win:
                save_position(self._pill_win.x, self._pill_win.y)
            else:
                self._toggle_flyout()
            return 0
        if msg == WM_MOUSELEAVE:
            self._pill_hovered = False
            self._render_and_position_pill()
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return None

    def _point_in_hud(self, sx: int, sy: int) -> bool:
        for win in (self._pill_win, self._flyout_win):
            if win and win.visible and win.x <= sx < win.x + win.w and win.y <= sy < win.y + win.h:
                return True
        return False

    def _on_flyout_msg(self, _hwnd: int, msg: int, _wparam: int, lparam: int) -> Optional[int]:
        from jacked.service.win_overlay.win32_api import signed_coords

        if msg == WM_MOUSEMOVE and self._flyout_win:
            self._flyout_win.track_mouse_leave()
            x, y = signed_coords(lparam)
            hit = hit_test(self._flyout_hits, x, y)
            key = f"use:{hit.payload.get('account_id')}" if hit and hit.action == "use_account" else (hit.action if hit else None)
            if key != self._flyout_hover:
                self._flyout_hover = key
                self._render_flyout_panel()
            return 0
        if msg == WM_MOUSELEAVE:
            if self._flyout_hover is not None:
                self._flyout_hover = None
                self._render_flyout_panel()
            return 0
        if msg == WM_LBUTTONUP:
            x, y = signed_coords(lparam)
            hit = hit_test(self._flyout_hits, x, y)
            if hit:
                self._dispatch_action(hit.action, hit.payload)
            return 0
        return None

    def _on_toast_msg(self, _hwnd: int, msg: int, _wparam: int, lparam: int) -> Optional[int]:
        from jacked.service.win_overlay.win32_api import signed_coords

        if msg == WM_MOUSEMOVE and self._toast_win:
            self._toast_win.track_mouse_leave()
            self._toast_paused = True
            x, y = signed_coords(lparam)
            hit = hit_test(self._toast_hits, x, y)
            key = hit.action if hit else None
            if key != self._toast_hover:
                self._toast_hover = key
                self._render_toast_window()
            return 0
        if msg == WM_MOUSELEAVE:
            self._toast_paused = False
            self._toast_hover = None
            self._toast_started_at = time.monotonic() - 1.0
            return 0
        if msg == WM_LBUTTONUP:
            x, y = signed_coords(lparam)
            hit = hit_test(self._toast_hits, x, y)
            if hit:
                self._dispatch_action(hit.action, hit.payload)
            return 0
        return None
