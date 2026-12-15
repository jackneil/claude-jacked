"""Win32 layered window helpers plus cross-platform overlay geometry math."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Callable, Optional

from PIL import Image

from jacked.atomic_io import atomic_write_text
from jacked.service.win_overlay.theme import rgba_to_premultiplied_bgra

logger = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"

WM_DESTROY = 0x0002
WM_TIMER = 0x0113
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MOUSELEAVE = 0x02A3
WM_HOTKEY = 0x0312
WM_APP = 0x8000

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SPI_GETWORKAREA = 0x0030
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
MOD_ALT = 0x0001
MOD_SHIFT = 0x0004
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_J = 0x4A
TME_LEAVE = 0x00000002


def default_pos_file() -> Path:
    return Path.home() / ".claude" / "jacked-overlay-pos.json"


def load_saved_position(path: Optional[Path] = None) -> Optional[tuple[int, int]]:
    """Read saved ``(x, y)`` pill coordinates, or None."""
    target = path or default_pos_file()
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        x, y = int(data["x"]), int(data["y"])
        return (x, y)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Mini-HUD: saved pill position unreadable, using the default (%s)", type(exc).__name__)
        return None


def save_position(x: int, y: int, path: Optional[Path] = None) -> None:
    """Persist ``(x, y)`` pill coordinates atomically."""
    target = path or default_pos_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, json.dumps({"x": int(x), "y": int(y)}))
    except OSError as exc:
        logger.debug("Could not save overlay position (%s)", type(exc).__name__)


def clamp_and_snap_position(
    x: int,
    y: int,
    w: int,
    h: int,
    work_rect: tuple[int, int, int, int],
    *,
    snap_px: int = 16,
    margin: int = 12,
) -> tuple[int, int]:
    """Clamp window inside *work_rect* ``(left, top, right, bottom)`` and snap near edges."""
    wl, wt, wr, wb = work_rect
    min_x = wl + margin
    max_x = max(min_x, wr - w - margin)
    min_y = wt + margin
    max_y = max(min_y, wb - h - margin)

    cx = max(wl, min(wr - w, x))
    cy = max(wt, min(wb - h, y))

    if abs(cx - min_x) <= snap_px:
        cx = min_x
    elif abs(cx - max_x) <= snap_px:
        cx = max_x
    if abs(cy - min_y) <= snap_px:
        cy = min_y
    elif abs(cy - max_y) <= snap_px:
        cy = max_y

    cx = max(wl, min(wr - w, cx))
    cy = max(wt, min(wb - h, cy))
    return int(cx), int(cy)


def default_pill_position(
    w: int, h: int, work_rect: tuple[int, int, int, int], *, margin: int = 16
) -> tuple[int, int]:
    wl, wt, wr, wb = work_rect
    return clamp_and_snap_position(wr - w - margin, wb - h - margin, w, h, work_rect, snap_px=0, margin=margin)


def compute_flyout_position(
    pill_rect: tuple[int, int, int, int],
    fly_w: int,
    fly_h: int,
    work_rect: tuple[int, int, int, int],
    *,
    gap: int = 8,
) -> tuple[int, int]:
    """Anchor flyout above or below *pill_rect* ``(px, py, pw, ph)`` within *work_rect*."""
    px, py, pw, ph = pill_rect
    wl, wt, wr, wb = work_rect
    fx = px + pw - fly_w
    fx = max(wl + 8, min(wr - fly_w - 8, fx))
    # Prefer above pill if room; else below pill
    if py - gap - fly_h >= wt + 8:
        fy = py - gap - fly_h
    else:
        fy = py + ph + gap
    fy = max(wt + 8, min(wb - fly_h - 8, fy))
    return int(fx), int(fy)


def compute_toast_position(
    toast_w: int, toast_h: int, work_rect: tuple[int, int, int, int], *, margin: int = 16
) -> tuple[int, int]:
    """Bottom-right corner above taskbar inside *work_rect*."""
    wl, wt, wr, wb = work_rect
    return max(wl + margin, wr - toast_w - margin), max(wt + margin, wb - toast_h - margin - 42)


if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32
    LRESULT = ctypes.c_ssize_t

    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class _BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_byte),
            ("BlendFlags", ctypes.c_byte),
            ("SourceConstantAlpha", ctypes.c_byte),
            ("AlphaFormat", ctypes.c_byte),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", ctypes.c_long),
            ("biHeight", ctypes.c_long),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.c_long),
            ("biYPelsPerMeter", ctypes.c_long),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HICON),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _TRACKMOUSEEVENT(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("hwndTrack", wintypes.HWND),
            ("dwHoverTime", wintypes.DWORD),
        ]

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT

    def get_work_area() -> tuple[int, int, int, int]:
        rect = wintypes.RECT()
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        return (0, 0, 1920, 1040)

    def get_window_dpi_scale(hwnd: int) -> float:
        try:
            dpi = user32.GetDpiForWindow(hwnd)
        except AttributeError:  # before Windows 10 1607 there is no per-window DPI
            return 1.0
        return max(1.0, float(dpi) / 96.0) if dpi > 0 else 1.0

    def signed_coords(lparam: int) -> tuple[int, int]:
        x = lparam & 0xFFFF
        y = (lparam >> 16) & 0xFFFF
        if x >= 0x8000:
            x -= 0x10000
        if y >= 0x8000:
            y -= 0x10000
        return x, y

    class LayeredWindow:
        """Topmost non-activating Win32 window updated with premultiplied RGBA bitmaps."""

        _registered_classes: dict[str, tuple[int, WNDPROC]] = {}

        def __init__(self, class_name: str, on_message: Callable[[int, int, int, int], Optional[int]]) -> None:
            self.class_name = class_name
            self._on_message = on_message
            self.hwnd: Optional[int] = None
            self.x = 0
            self.y = 0
            self.w = 0
            self.h = 0
            self.visible = False
            self._wndproc_ref: Optional[WNDPROC] = None

        def create(self) -> int:
            hinst = kernel32.GetModuleHandleW(None)

            def _proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                handled = self._on_message(hwnd, msg, wparam, lparam)
                if handled is not None:
                    return handled
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc_ref = WNDPROC(_proc)
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.hCursor = user32.LoadCursorW(None, 32512)
            wc.lpszClassName = self.class_name
            user32.RegisterClassExW(ctypes.byref(wc))

            ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            hwnd = user32.CreateWindowExW(
                ex_style, self.class_name, "", WS_POPUP,
                0, 0, 1, 1, None, None, hinst, None,
            )
            if not hwnd:
                raise OSError("CreateWindowExW failed")
            self.hwnd = int(hwnd)
            return self.hwnd

        def update_image(self, img: Image.Image, x: Optional[int] = None, y: Optional[int] = None) -> None:
            if not self.hwnd:
                return
            if x is not None:
                self.x = int(x)
            if y is not None:
                self.y = int(y)
            w, h = img.size
            self.w, self.h = w, h
            bgra = rgba_to_premultiplied_bgra(img)

            hdc_screen = user32.GetDC(None)
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            old = None
            try:
                if not hbmp or not bits.value:
                    return
                ctypes.memmove(bits.value, bgra, len(bgra))
                old = gdi32.SelectObject(hdc_mem, hbmp)
                pt_dst = _POINT(self.x, self.y)
                sz = _SIZE(w, h)
                pt_src = _POINT(0, 0)
                blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
                user32.UpdateLayeredWindow(
                    self.hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                    hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA,
                )
            finally:
                if old:
                    gdi32.SelectObject(hdc_mem, old)
                if hbmp:
                    gdi32.DeleteObject(hbmp)
                gdi32.DeleteDC(hdc_mem)
                user32.ReleaseDC(None, hdc_screen)

        def show(self) -> None:
            if self.hwnd and not self.visible:
                user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
                self.visible = True

        def hide(self) -> None:
            if self.hwnd and self.visible:
                user32.ShowWindow(self.hwnd, SW_HIDE)
                self.visible = False

        def track_mouse_leave(self) -> None:
            if not self.hwnd:
                return
            tme = _TRACKMOUSEEVENT(ctypes.sizeof(_TRACKMOUSEEVENT), TME_LEAVE, self.hwnd, 0)
            user32.TrackMouseEvent(ctypes.byref(tme))

        def destroy(self) -> None:
            if self.hwnd:
                user32.DestroyWindow(self.hwnd)
                self.hwnd = None
                self.visible = False
else:
    def get_work_area() -> tuple[int, int, int, int]:
        return (0, 0, 1920, 1040)

    def get_window_dpi_scale(_hwnd: int) -> float:
        return 1.0
