"""The Mini-HUD's GUI-thread half: its three windows and their messages.

Everything here runs on the controller's own message-loop thread
(``WinOverlayController._run_pump``); the thread-safe calls that feed it live
in ``controller``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

from jacked.service.win_overlay.flyout_renderer import render_flyout
from jacked.service.win_overlay.pill_renderer import render_pill
from jacked.service.win_overlay.theme import HitRect, hit_test
from jacked.service.win_overlay.toast_renderer import render_toast
from jacked.service.win_overlay.win32_api import (
    MOD_ALT,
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

WM_SYNC_SUMMARY = WM_APP + 1
WM_SHOW_TOAST = WM_APP + 2
HOTKEY_ID = 1
# A registered hotkey takes the chord from every program, so it must be one
# no program uses: Ctrl+Shift+J is Chrome's DevTools console, and Ctrl+Alt+J
# is AltGr+J, which types a letter on some layouts (Hungarian: í).
HOTKEY_MODS = MOD_CONTROL | MOD_ALT | MOD_SHIFT
HOTKEY_LABEL = "Ctrl+Alt+Shift+J"  # Settings > Appearance names it too
_TIMER_IDLE_DIM = 1
_TIMER_TOAST = 2
_TIMER_OUTSIDE = 3
_IDLE_DIM_MS = 6000
_TOAST_DURATION_S = 4.0
_DRAG_THRESHOLD_PX = 5


def hover_key(hit: Optional[HitRect]) -> Optional[str]:
    """What hovering *hit* lights up in the flyout.

    A Use button by its account, a target with its own ``hover`` key (a
    row's re-auth badge opens the dashboard too, but must not light the
    footer's Dashboard button), else the action.

    >>> hover_key(HitRect(0, 0, 1, 1, "use_account", {"account_id": 7}))
    'use:7'
    >>> hover_key(HitRect(0, 0, 1, 1, "open_dashboard", {"hover": "reauth:7"}))
    'reauth:7'
    >>> hover_key(HitRect(0, 0, 1, 1, "open_dashboard")), hover_key(None)
    ('open_dashboard', None)
    """
    if hit is None:
        return None
    if "hover" in hit.payload:
        return hit.payload["hover"]
    if hit.action == "use_account":
        return f"use:{hit.payload.get('account_id')}"
    return hit.action


def _user32():
    import ctypes

    return ctypes.windll.user32


def _cursor() -> tuple[int, int]:
    import ctypes
    from ctypes import wintypes

    pt = wintypes.POINT()
    _user32().GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


class _HudWindows:
    """The three windows: their state, rendering and the actions they run."""

    _enabled: bool
    _has_summary: bool
    _alerts_enabled: bool
    _state_lock: threading.Lock
    _pending_toast: Optional[dict[str, Any]]
    _on_action: Callable[[str, dict[str, Any]], None]
    _current_summary: Callable[[], dict[str, Any]]

    def _init_gui_state(self) -> None:
        self._pill_win = None
        self._flyout_win = None
        self._toast_win = None
        self._scale = 1.0
        self._pill_placed = False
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
        self._hotkey_registered = False
        self._hotkey_warned = False

    # -- windows ---------------------------------------------------------

    def _create_windows(self) -> None:
        from jacked.service.win_overlay.win32_api import LayeredWindow

        self._pill_win = LayeredWindow("JackedHudPill", self._on_pill_msg)
        self._flyout_win = LayeredWindow("JackedHudFlyout", self._on_flyout_msg)
        self._toast_win = LayeredWindow("JackedHudToast", self._on_toast_msg)
        pill_hwnd = self._pill_win.create()
        self._flyout_win.create()
        self._toast_win.create()
        self._scale = get_window_dpi_scale(pill_hwnd)
        self._sync_overlay()

    def _destroy_windows(self) -> None:
        self._sync_hotkey(False)
        for win in (self._toast_win, self._flyout_win, self._pill_win):
            if win:
                win.destroy()

    def _sync_overlay(self) -> None:
        """Show or hide the pill, and hold the hotkey, as the setting says.

        Nothing shows before the first summary: until then the saved setting
        is unknown, and a pill the user turned off flashed at every start.
        """
        shown = self._enabled and self._has_summary
        self._sync_hotkey(shown)
        if not shown:
            if self._flyout_open:
                self._toggle_flyout()
            if self._pill_win:
                self._pill_win.hide()
            return
        self._render_and_position_pill()
        if self._pill_win and not self._pill_win.visible:
            self._pill_win.show()
            _user32().SetTimer(self._pill_win.hwnd, _TIMER_IDLE_DIM, _IDLE_DIM_MS, None)
        if self._flyout_open:
            self._render_flyout_panel()

    def _sync_hotkey(self, want: bool) -> None:
        """Hold the hotkey only while the HUD is on: a registered hotkey
        takes the chord from every program."""
        hwnd = self._pill_win.hwnd if self._pill_win else None
        if not hwnd or want == self._hotkey_registered:
            return
        if not want:
            _user32().UnregisterHotKey(hwnd, HOTKEY_ID)
            self._hotkey_registered = False
        elif _user32().RegisterHotKey(hwnd, HOTKEY_ID, HOTKEY_MODS | MOD_NOREPEAT, VK_J):
            self._hotkey_registered = True
        elif not self._hotkey_warned:
            self._hotkey_warned = True
            logger.warning(
                "Mini-HUD: another program holds %s; click the pill to open the quick controls", HOTKEY_LABEL
            )

    # -- rendering -------------------------------------------------------

    def _render_and_position_pill(self) -> None:
        if not self._pill_win:
            return
        img, _ = render_pill(
            self._current_summary(), scale=self._scale,
            hovered=self._pill_hovered, dimmed=self._pill_dimmed,
        )
        work = get_work_area()
        w, h = img.size
        if self._pill_placed:
            px, py = clamp_and_snap_position(self._pill_win.x, self._pill_win.y, w, h, work)
        else:
            saved = load_saved_position()
            if saved is not None:
                px, py = clamp_and_snap_position(saved[0], saved[1], w, h, work)
            else:
                px, py = default_pill_position(w, h, work)
            self._pill_placed = True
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

    def _render_toast_window(self) -> None:
        if not self._toast_spec or not self._toast_win:
            return
        elapsed = time.monotonic() - self._toast_started_at
        rem = 1.0 if self._toast_paused else max(0.0, 1.0 - elapsed / self._toast_duration())
        img, self._toast_hits = render_toast(
            self._toast_spec, progress=rem, scale=self._scale, hovered_action=self._toast_hover
        )
        tx, ty = compute_toast_position(img.size[0], img.size[1], get_work_area())
        self._toast_win.update_image(img, tx, ty)
        self._toast_win.show()

    # -- actions ---------------------------------------------------------

    def _toggle_flyout(self) -> None:
        self._flyout_open = not self._flyout_open
        hwnd = self._pill_win.hwnd if self._pill_win else None
        if self._flyout_open:
            self._pill_dimmed = False
            self._render_and_position_pill()
            self._render_flyout_panel()
            if hwnd:
                _user32().SetTimer(hwnd, _TIMER_OUTSIDE, 150, None)
            return
        if self._flyout_win:
            self._flyout_win.hide()
        if hwnd:
            _user32().KillTimer(hwnd, _TIMER_OUTSIDE)
            # Opening undimmed the pill; dim it again after the idle time.
            _user32().SetTimer(hwnd, _TIMER_IDLE_DIM, _IDLE_DIM_MS, None)

    def _toast_duration(self) -> float:
        return float((self._toast_spec or {}).get("duration") or _TOAST_DURATION_S)

    def _dispatch_action(self, action: str, payload: dict[str, Any]) -> None:
        if action == "close":
            self._toggle_flyout()
        elif action == "dismiss_toast":
            self._hide_toast()
        elif action == "open_panel":
            self._hide_toast()
            if not self._flyout_open:
                self._toggle_flyout()
        elif action in ("use_account", "toggle_pause", "pause_30m", "open_dashboard"):
            if action in ("pause_30m", "use_account"):
                self._hide_toast()
            threading.Thread(
                target=self._run_action_safe, args=(action, payload), daemon=True
            ).start()

    def _run_action_safe(self, action: str, payload: dict[str, Any]) -> None:
        try:
            self._on_action(action, payload)
        except Exception as exc:  # noqa: BLE001 - a HUD click must never kill the loop
            logger.warning("Mini-HUD: action %s failed (%s)", action, type(exc).__name__)

    def _hide_toast(self) -> None:
        self._toast_spec = None
        if self._toast_win:
            self._toast_win.hide()
        if self._pill_win and self._pill_win.hwnd:
            _user32().KillTimer(self._pill_win.hwnd, _TIMER_TOAST)

    def _point_in_hud(self, sx: int, sy: int) -> bool:
        for win in (self._pill_win, self._flyout_win):
            if win and win.visible and win.x <= sx < win.x + win.w and win.y <= sy < win.y + win.h:
                return True
        return False

class HudMessages(_HudWindows):
    """The message handlers of the pill, the flyout and the toast."""

    def _init_gui_state(self) -> None:
        super()._init_gui_state()
        self._pill_handlers = {
            WM_SYNC_SUMMARY: self._on_sync_summary,
            WM_SHOW_TOAST: self._on_show_toast,
            WM_HOTKEY: self._on_hotkey,
            WM_TIMER: self._on_timer,
            WM_LBUTTONDOWN: self._on_pill_press,
            WM_MOUSEMOVE: self._on_pill_move,
            WM_LBUTTONUP: self._on_pill_release,
            WM_MOUSELEAVE: self._on_pill_leave,
            WM_DESTROY: self._on_destroy,
        }

    # -- pill messages ---------------------------------------------------

    def _on_pill_msg(self, hwnd: int, msg: int, wparam: int, _lparam: int) -> Optional[int]:
        handler = self._pill_handlers.get(msg)
        return handler(hwnd, wparam) if handler is not None else None

    def _on_sync_summary(self, _hwnd: int, _wparam: int) -> Optional[int]:
        self._sync_overlay()
        return 0

    def _on_show_toast(self, hwnd: int, _wparam: int) -> Optional[int]:
        with self._state_lock:
            spec, self._pending_toast = self._pending_toast, None
        # A notice answers the user's own click, so it shows with alerts off too.
        if spec and (spec.get("notice") or self._alerts_enabled):
            self._toast_spec = spec
            self._toast_started_at = time.monotonic()
            self._toast_paused = False
            self._render_toast_window()
            _user32().SetTimer(hwnd, _TIMER_TOAST, 80, None)
        return 0

    def _on_hotkey(self, _hwnd: int, wparam: int) -> Optional[int]:
        if wparam != HOTKEY_ID:
            return None
        if self._enabled:
            self._toggle_flyout()
        return 0

    def _on_timer(self, hwnd: int, wparam: int) -> Optional[int]:
        if wparam == _TIMER_IDLE_DIM and not self._pill_hovered and not self._flyout_open:
            self._pill_dimmed = True
            self._render_and_position_pill()
            _user32().KillTimer(hwnd, _TIMER_IDLE_DIM)  # the next hover re-arms it
        elif wparam == _TIMER_TOAST and self._toast_spec and not self._toast_paused:
            if (time.monotonic() - self._toast_started_at) >= self._toast_duration():
                self._hide_toast()
            else:
                self._render_toast_window()
        elif wparam == _TIMER_OUTSIDE and self._flyout_open:
            # Dismiss when the mouse button is down outside both pill and flyout
            if (_user32().GetAsyncKeyState(0x01) & 0x8000) and not self._dragging:
                if not self._point_in_hud(*_cursor()):
                    self._toggle_flyout()
        return 0

    def _on_pill_press(self, hwnd: int, _wparam: int) -> Optional[int]:
        self._dragging = True
        self._drag_moved = False
        self._drag_start_cursor = _cursor()
        self._drag_start_pos = (self._pill_win.x, self._pill_win.y)
        _user32().SetCapture(hwnd)
        return 0

    def _on_pill_move(self, hwnd: int, _wparam: int) -> Optional[int]:
        if not self._pill_hovered:
            self._pill_hovered = True
            self._pill_dimmed = False
            self._pill_win.track_mouse_leave()
            self._render_and_position_pill()
            _user32().SetTimer(hwnd, _TIMER_IDLE_DIM, _IDLE_DIM_MS, None)
        if self._dragging and self._pill_win:
            x, y = _cursor()
            dx = x - self._drag_start_cursor[0]
            dy = y - self._drag_start_cursor[1]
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

    def _on_pill_release(self, _hwnd: int, _wparam: int) -> Optional[int]:
        if not self._dragging:
            return None
        self._dragging = False
        _user32().ReleaseCapture()
        if self._drag_moved and self._pill_win:
            save_position(self._pill_win.x, self._pill_win.y)
        else:
            self._toggle_flyout()
        return 0

    def _on_pill_leave(self, _hwnd: int, _wparam: int) -> Optional[int]:
        self._pill_hovered = False
        self._render_and_position_pill()
        return 0

    def _on_destroy(self, _hwnd: int, _wparam: int) -> Optional[int]:
        _user32().PostQuitMessage(0)
        return 0

    # -- flyout and toast messages ---------------------------------------

    def _on_flyout_msg(self, _hwnd: int, msg: int, _wparam: int, lparam: int) -> Optional[int]:
        from jacked.service.win_overlay.win32_api import signed_coords

        if msg == WM_MOUSEMOVE and self._flyout_win:
            self._flyout_win.track_mouse_leave()
            key = hover_key(hit_test(self._flyout_hits, *signed_coords(lparam)))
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
            hit = hit_test(self._flyout_hits, *signed_coords(lparam))
            if hit:
                self._dispatch_action(hit.action, hit.payload)
            return 0
        return None

    def _on_toast_msg(self, _hwnd: int, msg: int, _wparam: int, lparam: int) -> Optional[int]:
        from jacked.service.win_overlay.win32_api import signed_coords

        if msg == WM_MOUSEMOVE and self._toast_win:
            self._toast_win.track_mouse_leave()
            self._toast_paused = True
            hit = hit_test(self._toast_hits, *signed_coords(lparam))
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
            hit = hit_test(self._toast_hits, *signed_coords(lparam))
            if hit:
                self._dispatch_action(hit.action, hit.payload)
            return 0
        return None
