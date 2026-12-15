"""2x-supersampled renderer for the floating Mini-HUD pill."""

from __future__ import annotations

from typing import Any

from PIL import Image, ImageDraw

from jacked.service.icon import render_mark
from jacked.service.pill_text import menubar_title
from jacked.service.usage_tooltip import select_display_summary
from jacked.service.win_overlay import theme

_SS = 2


def pill_label(data: dict[str, Any]) -> str:
    """The pill text: the macOS menu-bar title, with "W " in worst mode.

    One formatter for every pill, so the model limit that actually blocks an
    account shows here too.

    >>> cap = {"label": "Fable", "utilization": 100.0}
    >>> pill_label({"active": {"five_hour": None, "seven_day": 74.0, "model_cap": cap}})
    '7d 74%·F100%'
    >>> pill_label({"pill_mode": "worst", "worst": {"five_hour": 91.0, "seven_day": 40.0}})
    'W 91%·40%'
    >>> pill_label({})
    '-'
    """
    target = select_display_summary(data)
    prefix = "W " if data.get("pill_mode") == "worst" and isinstance(target, dict) else ""
    return prefix + menubar_title(target if isinstance(target, dict) else None)


def _dot_color(data: dict[str, Any]) -> tuple[int, int, int, int]:
    """The usage color, or gray when there is no reading or it went stale.

    >>> _dot_color({}) == theme.TEXT_UNKNOWN
    True
    >>> _dot_color({"active": {"color": "red"}}) == theme.RED
    True
    >>> _dot_color({"active": {"color": "red"}, "stale": True}) == theme.TEXT_UNKNOWN
    True
    """
    target = select_display_summary(data)
    color = target.get("color") if isinstance(target, dict) else None
    if data.get("stale") or color not in theme.STATUS_COLORS:
        return theme.TEXT_UNKNOWN
    return theme.status_color(color)


def _render_icon_only_pill(
    dot_color: tuple[int, int, int, int],
    *,
    paused: bool,
    scale: float,
    hovered: bool,
    dimmed: bool,
) -> tuple[Image.Image, list[theme.HitRect]]:
    w_log = max(28, int(round(36 * scale)))
    h_log = max(28, int(round(32 * scale)))
    w, h = w_log * _SS, h_log * _SS
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fill = theme.SURFACE_HOVER_BG if hovered else theme.GLASS_BG
    border = theme.BORDER_LIGHT if hovered else theme.BORDER
    theme.composite_rounded_rect(img, (0, 0, w - 1, h - 1), radius=10 * _SS, fill=fill, outline=border, width=_SS)
    mark_sz = int(round(18 * scale * _SS))
    mark = render_mark(dot_color, mark_sz)
    img.alpha_composite(mark, ((w - mark_sz) // 2, (h - mark_sz) // 2))
    draw = ImageDraw.Draw(img)
    badge_r = max(2, int(round(3 * scale * _SS)))
    bx = w - int(round(7 * scale * _SS))
    by = h - int(round(7 * scale * _SS))
    dot = theme.YELLOW if paused else dot_color
    draw.ellipse([bx - badge_r, by - badge_r, bx + badge_r, by + badge_r], fill=dot)
    final = img.resize((w_log, h_log), Image.Resampling.LANCZOS)
    if dimmed and not hovered:
        final = theme.dim_image(final, 0.50)
    return final, [theme.HitRect(0, 0, w_log, h_log, "toggle_flyout")]


def _draw_text_pill(label_txt: str, colors, swap_icon, scale: float, hovered: bool):
    """The supersampled text pill: dot, label and the auto-swap icon.

    *colors* is (dot, text); *swap_icon* is (name, color) or None. Returns
    (image, logical width, logical height).
    """
    dot_color, text_color = colors
    font = theme.load_font(int(round(12 * scale * _SS)), "semibold")
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10), (0, 0, 0, 0)))
    bbox = probe.textbbox((0, 0), label_txt, font=font)
    text_w = max(20, bbox[2] - bbox[0])
    text_h = max(12, bbox[3] - bbox[1])

    pad_x = int(round(11 * scale * _SS))
    dot_sz = int(round(8 * scale * _SS))
    gap = int(round(8 * scale * _SS))
    swap_w = int(round(12 * scale * _SS)) if swap_icon else 0
    swap_gap = int(round(7 * scale * _SS)) if swap_w else 0

    w_px = pad_x * 2 + dot_sz + gap + text_w + swap_gap + swap_w
    h_px = int(round(30 * scale * _SS))
    # Snap downsampled size neatly from supersampled canvas
    w_log = max(56, (w_px + _SS - 1) // _SS)
    h_log = max(26, (h_px + _SS - 1) // _SS)
    w, h = w_log * _SS, h_log * _SS

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fill = theme.SURFACE_HOVER_BG if hovered else theme.GLASS_BG
    border = theme.BORDER_LIGHT if hovered else theme.BORDER
    theme.composite_rounded_rect(
        img, (0, 0, w - 1, h - 1), radius=h // 2, fill=fill, outline=border, width=_SS
    )
    draw = ImageDraw.Draw(img)
    dot_y = (h - dot_sz) // 2
    theme.draw_icon(draw, "dot", (pad_x, dot_y, pad_x + dot_sz, dot_y + dot_sz), dot_color)
    tx = pad_x + dot_sz + gap
    ty = (h - text_h) // 2 - bbox[1]
    draw.text((tx, ty), label_txt, font=font, fill=text_color)
    if swap_icon:
        sx, sy = tx + text_w + swap_gap, (h - swap_w) // 2
        theme.draw_icon(draw, swap_icon[0], (sx, sy, sx + swap_w, sy + swap_w), swap_icon[1], stroke=_SS)
    return img, w_log, h_log


def render_pill(
    summary_data: dict[str, Any],
    *,
    scale: float = 1.0,
    hovered: bool = False,
    dimmed: bool = False,
) -> tuple[Image.Image, list[theme.HitRect]]:
    """Render the floating pill bitmap and return ``(rgba_image, hit_rects)``."""
    data = summary_data or {}
    swap = data.get("auto_swap") or {}
    paused = bool(swap.get("paused"))
    dot_color = _dot_color(data)

    if data.get("pill_mode") == "icon":
        return _render_icon_only_pill(
            dot_color, paused=paused, scale=scale, hovered=hovered, dimmed=dimmed
        )

    swap_icon = ("pause", theme.YELLOW) if paused else (("bolt", theme.TEAL) if swap.get("enabled") else None)
    text_color = theme.TEXT_DIM if data.get("stale") else theme.TEXT_PRIMARY
    img, w_log, h_log = _draw_text_pill(pill_label(data), (dot_color, text_color), swap_icon, scale, hovered)
    final = img.resize((w_log, h_log), Image.Resampling.LANCZOS)
    if dimmed and not hovered:
        final = theme.dim_image(final, 0.50)
    return final, [theme.HitRect(0, 0, w_log, h_log, "toggle_flyout")]
