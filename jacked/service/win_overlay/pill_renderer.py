"""2x-supersampled renderer for the floating Mini-HUD pill."""

from __future__ import annotations

import math
from typing import Any, Optional

from PIL import Image, ImageDraw

from jacked.service.icon import render_mark
from jacked.service.pill_text import finite_number
from jacked.service.usage_tooltip import select_display_summary
from jacked.service.win_overlay import theme

_SS = 2


def _fmt_pct(value: Any) -> Optional[str]:
    num = finite_number(value)
    if num is None:
        return None
    return f"{math.floor(num + 0.5)}%"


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


def render_pill(
    summary_data: dict[str, Any],
    *,
    scale: float = 1.0,
    hovered: bool = False,
    dimmed: bool = False,
) -> tuple[Image.Image, list[theme.HitRect]]:
    """Render the floating pill bitmap and return ``(rgba_image, hit_rects)``."""
    data = summary_data or {}
    pill_mode = data.get("pill_mode") or "active"
    target = select_display_summary(data)
    swap = data.get("auto_swap") or {}
    paused = bool(swap.get("paused"))
    dot_color = theme.status_color(target.get("color") if isinstance(target, dict) else "green")

    if pill_mode == "icon":
        return _render_icon_only_pill(
            dot_color, paused=paused, scale=scale, hovered=hovered, dimmed=dimmed
        )

    five_txt = _fmt_pct(target.get("five_hour")) if isinstance(target, dict) else None
    seven_txt = _fmt_pct(target.get("seven_day")) if isinstance(target, dict) else None
    if five_txt is not None and seven_txt is not None:
        primary_txt = f"{five_txt}  {seven_txt}"
    elif seven_txt is not None:
        primary_txt = f"7d {seven_txt}"
    elif five_txt is not None:
        primary_txt = f"5h {five_txt}"
    else:
        primary_txt = "jacked"

    prefix = "W " if pill_mode == "worst" and target is not None else ""
    label_txt = prefix + primary_txt

    font = theme.load_font(int(round(12 * scale * _SS)), "semibold")
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10), (0, 0, 0, 0)))
    bbox = probe.textbbox((0, 0), label_txt, font=font)
    text_w = max(20, bbox[2] - bbox[0])
    text_h = max(12, bbox[3] - bbox[1])

    pad_x = int(round(11 * scale * _SS))
    dot_sz = int(round(8 * scale * _SS))
    gap = int(round(8 * scale * _SS))
    swap_w = int(round(12 * scale * _SS)) if (paused or swap.get("enabled")) else 0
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
    draw.text((tx, ty), label_txt, font=font, fill=theme.TEXT_PRIMARY)

    if swap_w:
        sx = tx + text_w + swap_gap
        sy = (h - swap_w) // 2
        icon_name = "pause" if paused else "bolt"
        icon_col = theme.YELLOW if paused else theme.TEAL
        theme.draw_icon(draw, icon_name, (sx, sy, sx + swap_w, sy + swap_w), icon_col, stroke=_SS)

    final = img.resize((w_log, h_log), Image.Resampling.LANCZOS)
    if dimmed and not hovered:
        final = theme.dim_image(final, 0.50)
    return final, [theme.HitRect(0, 0, w_log, h_log, "toggle_flyout")]
