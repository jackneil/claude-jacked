"""2x-supersampled renderer for the interactive quick-control Click Flyout."""

from __future__ import annotations

import math
from typing import Any, Optional

from PIL import Image, ImageDraw

from jacked.service.pill_text import finite_number
from jacked.service.win_overlay import theme

_SS = 2
_MAX_ACCOUNTS = 6


def _pct_str(val: Any) -> str:
    num = finite_number(val)
    if num is None:
        return "--"
    return f"{math.floor(num + 0.5)}%"


def _truncate(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    if not text:
        return ""
    if draw.textlength(text, font=font) <= max_w:
        return text
    trimmed = text
    while len(trimmed) > 3 and draw.textlength(trimmed + "...", font=font) > max_w:
        trimmed = trimmed[:-1]
    return trimmed + "..."


def _sort_accounts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(accounts, key=lambda a: (not bool(a.get("is_active_account")), a.get("id") or 0))


def _countdown_label(active: Optional[dict]) -> str:
    if not isinstance(active, dict):
        return ""
    nxt = finite_number(active.get("next_refresh_at"))
    if nxt is None:
        return ""
    import time

    secs = int(round(nxt - time.time()))
    if secs <= 0:
        return "refreshing"
    if secs < 60:
        return f"next {secs}s"
    return f"next {secs // 60}m"


def render_flyout(
    summary_data: dict[str, Any],
    *,
    scale: float = 1.0,
    hovered_action: Optional[str] = None,
) -> tuple[Image.Image, list[theme.HitRect]]:
    """Render the interactive flyout card and return ``(rgba_image, hit_rects)``."""
    data = summary_data or {}
    accounts = _sort_accounts(list(data.get("accounts") or []))
    visible = accounts[:_MAX_ACCOUNTS]
    hidden_count = max(0, len(accounts) - _MAX_ACCOUNTS)
    remote_locked = bool(data.get("remote_locked"))
    swap = data.get("auto_swap") or {}

    def sc(px: int) -> int:
        return max(1, int(round(px * scale)))

    w_log = sc(348)
    pad = sc(12)
    head_h = sc(38)
    row_h = sc(54)
    row_gap = sc(6)
    empty_h = sc(58)
    extra_h = sc(18) if hidden_count > 0 else 0
    foot_h = sc(44)
    body_h = len(visible) * row_h + max(0, len(visible) - 1) * row_gap if visible else empty_h
    h_log = head_h + pad // 2 + body_h + extra_h + sc(10) + foot_h

    w, h = w_log * _SS, h_log * _SS
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    theme.composite_rounded_rect(
        img, (0, 0, w - 1, h - 1), radius=sc(12) * _SS,
        fill=theme.GLASS_BG, outline=theme.BORDER_LIGHT, width=_SS,
    )
    draw = ImageDraw.Draw(img)
    hits: list[theme.HitRect] = []

    f_title = theme.load_font(sc(11) * _SS, "bold")
    f_sub = theme.load_font(sc(10) * _SS, "regular")
    f_email = theme.load_font(sc(12) * _SS, "semibold")
    f_mono = theme.load_font(sc(10) * _SS, "mono")
    f_btn = theme.load_font(sc(10) * _SS, "semibold")

    # Header
    dot_box = (pad * _SS, sc(15) * _SS, (pad + sc(7)) * _SS, sc(22) * _SS)
    theme.draw_icon(draw, "dot", dot_box, theme.TEAL)
    draw.text(((pad + sc(13)) * _SS, sc(11) * _SS), "JACKED", font=f_title, fill=theme.TEXT_MUTED)
    cd = _countdown_label(data.get("active"))
    if cd:
        cd_w = int(draw.textlength(cd, font=f_sub))
        draw.text((w - pad * _SS - sc(26) * _SS - cd_w, sc(12) * _SS), cd, font=f_sub, fill=theme.TEXT_DIM)

    close_x, close_y, close_sz = w_log - pad - sc(18), sc(10), sc(18)
    close_key = "close"
    if hovered_action == close_key:
        theme.composite_rounded_rect(
            img,
            (close_x * _SS, close_y * _SS, (close_x + close_sz) * _SS, (close_y + close_sz) * _SS),
            radius=sc(5) * _SS, fill=theme.SURFACE_HOVER_BG,
        )
        draw = ImageDraw.Draw(img)
    theme.draw_icon(
        draw, "close",
        ((close_x + sc(4)) * _SS, (close_y + sc(4)) * _SS, (close_x + sc(14)) * _SS, (close_y + sc(14)) * _SS),
        theme.TEXT_MUTED, stroke=_SS,
    )
    hits.append(theme.HitRect(close_x, close_y, close_sz, close_sz, "close"))

    y_cur = head_h
    if not visible:
        draw.text((pad * _SS, (y_cur + sc(16)) * _SS), "No active accounts connected.", font=f_email, fill=theme.TEXT_MUTED)
    for acct in visible:
        rx, ry, rw, rh = pad, y_cur, w_log - pad * 2, row_h
        is_act = bool(acct.get("is_active_account"))
        fill = theme.SURFACE_ACTIVE_BG if is_act else theme.SURFACE_BG
        outline = theme.BORDER_ACTIVE if is_act else theme.BORDER
        theme.composite_rounded_rect(
            img, (rx * _SS, ry * _SS, (rx + rw) * _SS, (ry + rh) * _SS),
            radius=sc(9) * _SS, fill=fill, outline=outline, width=_SS,
        )
        draw = ImageDraw.Draw(img)
        prov = (acct.get("provider") or "claude").lower()
        p_col = theme.PROVIDER_COLORS.get(prov, theme.VIOLET)
        px = (rx + sc(9)) * _SS
        py = (ry + sc(12)) * _SS
        theme.draw_icon(draw, "dot", (px, py, px + sc(7) * _SS, py + sc(7) * _SS), p_col)

        # Right-side action/badge budget on top row
        right_x = rx + rw - sc(9)
        if not is_act and acct.get("id") is not None:
            btn_w, btn_h = sc(38), sc(18)
            bx = right_x - btn_w
            by = ry + sc(7)
            use_key = f"use:{acct.get('id')}"
            b_fill = theme.SURFACE_HOVER_BG if hovered_action == use_key else (139, 92, 246, 56)
            if remote_locked:
                b_fill = (51, 65, 85, 90)
            b_outline = theme.VIOLET if not remote_locked else theme.BORDER
            theme.composite_rounded_rect(
                img, (bx * _SS, by * _SS, (bx + btn_w) * _SS, (by + btn_h) * _SS),
                radius=sc(5) * _SS, fill=b_fill, outline=b_outline, width=_SS,
            )
            draw = ImageDraw.Draw(img)
            t_col = theme.TEXT_DIM if remote_locked else theme.TEXT_PRIMARY
            utw = int(draw.textlength("Use", font=f_btn))
            draw.text((bx * _SS + (btn_w * _SS - utw) // 2, (by + sc(3)) * _SS), "Use", font=f_btn, fill=t_col)
            if not remote_locked:
                hits.append(theme.HitRect(bx, by, btn_w, btn_h, "use_account", {"account_id": acct.get("id")}))
            right_x = bx - sc(5)
        elif is_act:
            act_w, act_h = sc(44), sc(16)
            ax = right_x - act_w
            ay = ry + sc(8)
            theme.composite_rounded_rect(
                img, (ax * _SS, ay * _SS, (ax + act_w) * _SS, (ay + act_h) * _SS),
                radius=sc(4) * _SS, fill=(45, 212, 191, 40), outline=theme.BORDER_ACTIVE, width=_SS,
            )
            draw = ImageDraw.Draw(img)
            draw.text(((ax + sc(7)) * _SS, (ay + sc(2)) * _SS), "active", font=f_btn, fill=theme.TEAL)
            right_x = ax - sc(5)

        if (acct.get("live_session_count") or 0) > 0:
            live_txt = f"{int(acct['live_session_count'])} live"
            lw = sc(38)
            lx = right_x - lw
            ly = ry + sc(8)
            theme.composite_rounded_rect(
                img, (lx * _SS, ly * _SS, (lx + lw) * _SS, (ly + sc(16)) * _SS),
                radius=sc(4) * _SS, fill=(52, 211, 153, 35),
            )
            draw = ImageDraw.Draw(img)
            draw.text(((lx + sc(6)) * _SS, (ly + sc(2)) * _SS), live_txt, font=f_btn, fill=theme.GREEN)
            right_x = lx - sc(5)

        if acct.get("needs_reauth"):
            rw_badge = sc(44)
            rx_b = right_x - rw_badge
            ry_b = ry + sc(8)
            theme.composite_rounded_rect(
                img, (rx_b * _SS, ry_b * _SS, (rx_b + rw_badge) * _SS, (ry_b + sc(16)) * _SS),
                radius=sc(4) * _SS, fill=(251, 191, 36, 38),
            )
            draw = ImageDraw.Draw(img)
            draw.text(((rx_b + sc(5)) * _SS, (ry_b + sc(2)) * _SS), "re-auth", font=f_btn, fill=theme.YELLOW)
            right_x = rx_b - sc(5)

        label_x = rx + sc(21)
        max_lbl_px = max(sc(60), right_x - label_x - sc(4)) * _SS
        lbl = _truncate(draw, str(acct.get("label") or acct.get("email") or ""), f_email, max_lbl_px)
        draw.text((label_x * _SS, (ry + sc(8)) * _SS), lbl, font=f_email, fill=theme.TEXT_PRIMARY)

        # Dual 5h + 7d mini bars
        _draw_mini_bar(img, draw, rx + sc(21), ry + sc(31), (rw - sc(32)) // 2 - sc(6), "5h", acct.get("five_hour"), sc, f_mono)
        _draw_mini_bar(img, draw, rx + sc(21) + (rw - sc(32)) // 2 + sc(6), ry + sc(31), (rw - sc(32)) // 2 - sc(6), "7d", acct.get("seven_day"), sc, f_mono)
        draw = ImageDraw.Draw(img)
        y_cur += row_h + row_gap

    if hidden_count > 0:
        draw.text((pad * _SS, (y_cur + sc(2)) * _SS), f"+{hidden_count} more on Dashboard", font=f_sub, fill=theme.TEXT_DIM)

    # Sticky Footer
    fy = h_log - foot_h
    theme.composite_rounded_rect(
        img, (0, fy * _SS, w - 1, h - 1), radius=sc(12) * _SS,
        fill=theme.SURFACE_BG, outline=theme.BORDER, width=_SS,
    )
    draw = ImageDraw.Draw(img)
    paused = bool(swap.get("paused"))
    enabled = bool(swap.get("enabled"))
    if paused:
        rem = max(1, math.ceil((swap.get("pause_remaining_seconds") or 0) / 60))
        st_txt, st_col = f"Paused {rem}m", theme.YELLOW
    elif enabled:
        st_txt, st_col = "Swap ON", theme.GREEN
    else:
        st_txt, st_col = "Swap OFF", theme.TEXT_MUTED
    draw.text((pad * _SS, (fy + sc(15)) * _SS), st_txt, font=f_btn, fill=st_col)

    nt = swap.get("next_target")
    if isinstance(nt, dict) and (nt.get("label") or nt.get("email")):
        nt_label = _truncate(draw, f"Next: {nt.get('label') or nt.get('email')}", f_sub, sc(110) * _SS)
        draw.text(((pad + sc(66)) * _SS, (fy + sc(15)) * _SS), nt_label, font=f_sub, fill=theme.TEXT_DIM)

    fx_right = w_log - pad
    dash_w, btn_h = sc(68), sc(24)
    dx = fx_right - dash_w
    dy = fy + sc(10)
    dash_fill = theme.SURFACE_HOVER_BG if hovered_action == "open_dashboard" else (45, 212, 191, 32)
    theme.composite_rounded_rect(
        img, (dx * _SS, dy * _SS, (dx + dash_w) * _SS, (dy + btn_h) * _SS),
        radius=sc(6) * _SS, fill=dash_fill, outline=theme.BORDER_ACTIVE, width=_SS,
    )
    draw = ImageDraw.Draw(img)
    dtw = int(draw.textlength("Dashboard", font=f_btn))
    draw.text((dx * _SS + (dash_w * _SS - dtw) // 2, (dy + sc(6)) * _SS), "Dashboard", font=f_btn, fill=theme.TEAL)
    hits.append(theme.HitRect(dx, dy, dash_w, btn_h, "open_dashboard"))
    fx_right = dx - sc(6)

    if (enabled or paused) and not remote_locked:
        sw_label = "Resume" if paused else "Pause 30m"
        sw_w = sc(56 if paused else 70)
        sx = fx_right - sw_w
        sw_fill = theme.SURFACE_HOVER_BG if hovered_action == "toggle_pause" else (255, 255, 255, 22)
        theme.composite_rounded_rect(
            img, (sx * _SS, dy * _SS, (sx + sw_w) * _SS, (dy + btn_h) * _SS),
            radius=sc(6) * _SS, fill=sw_fill, outline=theme.BORDER_LIGHT, width=_SS,
        )
        draw = ImageDraw.Draw(img)
        stw = int(draw.textlength(sw_label, font=f_btn))
        draw.text((sx * _SS + (sw_w * _SS - stw) // 2, (dy + sc(6)) * _SS), sw_label, font=f_btn, fill=theme.TEXT_PRIMARY)
        hits.append(theme.HitRect(sx, dy, sw_w, btn_h, "toggle_pause"))

    return img.resize((w_log, h_log), Image.Resampling.LANCZOS), hits


def _draw_mini_bar(img, draw, x, y, width, label, pct_val, sc, font) -> None:
    draw.text((x * _SS, y * _SS), label, font=font, fill=theme.TEXT_DIM)
    pct_txt = _pct_str(pct_val)
    num = finite_number(pct_val)
    col = theme.GREEN if (num is None or num < 71) else (theme.YELLOW if num < 90 else theme.RED)
    bar_x = x + sc(20)
    bar_w = max(sc(24), width - sc(52))
    bar_y = y + sc(4)
    bar_h = sc(5)
    theme.composite_rounded_rect(
        img, (bar_x * _SS, bar_y * _SS, (bar_x + bar_w) * _SS, (bar_y + bar_h) * _SS),
        radius=max(2, (bar_h * _SS) // 2), fill=theme.BAR_TRACK,
    )
    if num is not None and num > 0:
        fill_w = max(sc(3), int(round(bar_w * min(100.0, num) / 100.0)))
        theme.composite_rounded_rect(
            img, (bar_x * _SS, bar_y * _SS, (bar_x + fill_w) * _SS, (bar_y + bar_h) * _SS),
            radius=max(2, (bar_h * _SS) // 2), fill=col,
        )
    draw = ImageDraw.Draw(img)
    draw.text(((bar_x + bar_w + sc(6)) * _SS, y * _SS), pct_txt, font=font, fill=theme.TEXT_PRIMARY)
