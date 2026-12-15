"""2x-supersampled renderer for the interactive quick-control Click Flyout."""

from __future__ import annotations

import math
from typing import Any, Optional

from PIL import Image, ImageDraw

from jacked.service.menubar_summary import usage_color_class
from jacked.service.pill_text import finite_number, model_cap_tag, percent_label
from jacked.service.win_overlay import theme

_SS = 2
_MAX_ACCOUNTS = 6


def _pct_str(val: Any) -> str:
    """The menu-bar percent label, or "--" with no reading.

    >>> _pct_str(40.5), _pct_str(None)
    ('41%', '--')
    """
    num = finite_number(val)
    return "--" if num is None else percent_label(num)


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


def _pause_label(seconds: Any) -> str:
    """The pause left, worded like /panel's footer.

    >>> _pause_label(1500), _pause_label(7200), _pause_label(None)
    ('Paused 25m', 'Paused 2h', 'Paused 1m')
    """
    mins = max(1, math.ceil((finite_number(seconds) or 0) / 60))
    return f"Paused {mins // 60}h" if mins >= 60 else f"Paused {mins}m"


def _bar_slots(acct: dict[str, Any]) -> list[tuple[str, Any]]:
    """(tag, percent) per bar: 5h, 7d, and the model limit when it has one.

    >>> _bar_slots({"five_hour": 1, "seven_day": 2})
    [('5h', 1), ('7d', 2)]
    >>> _bar_slots({"five_hour": None, "seven_day": 74, "model_cap": {"label": "Fable", "utilization": 100}})
    [('5h', None), ('7d', 74), ('F', 100)]
    """
    slots = [("5h", acct.get("five_hour")), ("7d", acct.get("seven_day"))]
    cap = acct.get("model_cap")
    if isinstance(cap, dict) and finite_number(cap.get("utilization")) is not None:
        slots.append((model_cap_tag(cap.get("label") or "Model"), cap.get("utilization")))
    return slots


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


class _Canvas:
    """The supersampled image, its fonts, the hover key and the hit list."""

    def __init__(self, w_log: int, h_log: int, scale: float, hovered: Optional[str]) -> None:
        self.scale = scale
        self.hovered = hovered
        self.w_log, self.h_log = w_log, h_log
        self.w, self.h = w_log * _SS, h_log * _SS
        self.img = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        self.draw = ImageDraw.Draw(self.img)
        self.hits: list[theme.HitRect] = []
        self.chip_w = 0  # width of the badge drawn last
        self.stale = False  # the last summary read failed
        sc = self.sc
        self.f_title = theme.load_font(sc(11) * _SS, "bold")
        self.f_sub = theme.load_font(sc(10) * _SS, "regular")
        self.f_email = theme.load_font(sc(12) * _SS, "semibold")
        self.f_mono = theme.load_font(sc(10) * _SS, "mono")
        self.f_btn = theme.load_font(sc(10) * _SS, "semibold")

    def sc(self, px: int) -> int:
        return max(1, int(round(px * self.scale)))

    def rect(self, box: tuple[int, int, int, int], radius: int, fill, outline=None, width: int = 1) -> None:
        """Composite a rounded rectangle (*box* in supersampled pixels)."""
        theme.composite_rounded_rect(self.img, box, radius=radius, fill=fill, outline=outline, width=width)
        self.draw = ImageDraw.Draw(self.img)

    def finish(self) -> tuple[Image.Image, list[theme.HitRect]]:
        return self.img.resize((self.w_log, self.h_log), Image.Resampling.LANCZOS), self.hits


def _box(x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
    """A logical-pixel box in supersampled pixels."""
    return (x0 * _SS, y0 * _SS, x1 * _SS, y1 * _SS)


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

    def sc(px: int) -> int:
        return max(1, int(round(px * scale)))

    pad, head_h, row_h, row_gap, foot_h = sc(12), sc(38), sc(54), sc(6), sc(44)
    extra_h = sc(18) if hidden_count > 0 else 0
    body_h = len(visible) * row_h + max(0, len(visible) - 1) * row_gap if visible else sc(58)
    c = _Canvas(sc(348), head_h + pad // 2 + body_h + extra_h + sc(10) + foot_h, scale, hovered_action)
    c.stale = bool(data.get("stale"))
    c.rect((0, 0, c.w - 1, c.h - 1), radius=sc(12) * _SS, fill=theme.GLASS_BG, outline=theme.BORDER_LIGHT, width=_SS)

    _draw_header(c, data)
    y_cur = head_h
    if not visible:
        c.draw.text((pad * _SS, (y_cur + sc(16)) * _SS), "No active accounts connected.", font=c.f_email, fill=theme.TEXT_MUTED)
    for acct in visible:
        _draw_row(c, acct, y_cur, remote_locked)
        y_cur += row_h + row_gap
    if hidden_count > 0:
        c.draw.text((pad * _SS, (y_cur + sc(2)) * _SS), f"+{hidden_count} more on Dashboard", font=c.f_sub, fill=theme.TEXT_DIM)
    _draw_footer(c, data.get("auto_swap") or {}, remote_locked)
    return c.finish()


def _draw_header(c: _Canvas, data: dict[str, Any]) -> None:
    sc, pad = c.sc, c.sc(12)
    theme.draw_icon(c.draw, "dot", (pad * _SS, sc(15) * _SS, (pad + sc(7)) * _SS, sc(22) * _SS), theme.TEAL)
    c.draw.text(((pad + sc(13)) * _SS, sc(11) * _SS), "JACKED", font=c.f_title, fill=theme.TEXT_MUTED)
    # Stale: the last read failed, so these numbers are not current, and no
    # refresh is coming on its schedule.
    cd = "usage not current" if c.stale else _countdown_label(data.get("active"))
    if cd:
        cd_w = int(c.draw.textlength(cd, font=c.f_sub))
        cd_col = theme.YELLOW if c.stale else theme.TEXT_DIM
        c.draw.text((c.w - pad * _SS - sc(26) * _SS - cd_w, sc(12) * _SS), cd, font=c.f_sub, fill=cd_col)

    close_x, close_y, close_sz = c.w_log - pad - sc(18), sc(10), sc(18)
    if c.hovered == "close":
        c.rect(_box(close_x, close_y, close_x + close_sz, close_y + close_sz), radius=sc(5) * _SS, fill=theme.SURFACE_HOVER_BG)
    theme.draw_icon(
        c.draw, "close",
        _box(close_x + sc(4), close_y + sc(4), close_x + sc(14), close_y + sc(14)),
        theme.TEXT_MUTED, stroke=_SS,
    )
    c.hits.append(theme.HitRect(close_x, close_y, close_sz, close_sz, "close"))


def _draw_row(c: _Canvas, acct: dict[str, Any], ry: int, remote_locked: bool) -> None:
    sc = c.sc
    rx, rw, rh = sc(12), c.w_log - sc(12) * 2, sc(54)
    is_act = bool(acct.get("is_active_account"))
    c.rect(
        _box(rx, ry, rx + rw, ry + rh), radius=sc(9) * _SS,
        fill=theme.SURFACE_ACTIVE_BG if is_act else theme.SURFACE_BG,
        outline=theme.BORDER_ACTIVE if is_act else theme.BORDER, width=_SS,
    )
    p_col = theme.PROVIDER_COLORS.get((acct.get("provider") or "claude").lower(), theme.VIOLET)
    px, py = (rx + sc(9)) * _SS, (ry + sc(12)) * _SS
    theme.draw_icon(c.draw, "dot", (px, py, px + sc(7) * _SS, py + sc(7) * _SS), p_col)

    right_x = _draw_use_or_active(c, acct, rx + rw - sc(9), ry, remote_locked)
    if (acct.get("live_session_count") or 0) > 0:
        right_x = _draw_chip(c, f"{int(acct['live_session_count'])} live", (right_x, ry, sc(38), sc(6)), (52, 211, 153, 35), theme.GREEN)
    if acct.get("needs_reauth"):
        right_x = _draw_chip(c, "re-auth", (right_x, ry, sc(44), sc(5)), (251, 191, 36, 38), theme.YELLOW)
        # Re-auth runs on the dashboard: the badge opens it.
        c.hits.append(theme.HitRect(
            right_x + sc(5), ry + sc(8), c.chip_w, sc(16), "open_dashboard", {"hover": f"reauth:{acct.get('id')}"}
        ))

    label_x = rx + sc(21)
    max_lbl_px = max(sc(60), right_x - label_x - sc(4)) * _SS
    email = str(acct.get("email") or "")
    text = theme.drawable_label(str(acct.get("label") or email), email, c.f_email)
    lbl = _truncate(c.draw, text, c.f_email, max_lbl_px)
    c.draw.text((label_x * _SS, (ry + sc(8)) * _SS), lbl, font=c.f_email, fill=theme.TEXT_PRIMARY)

    # 5h + 7d mini bars, and the model limit when the account has one
    slots = _bar_slots(acct)
    slot_w = (rw - sc(32)) // len(slots)
    for i, (tag, pct) in enumerate(slots):
        x = rx + sc(21) + i * (slot_w + sc(6))
        _draw_mini_bar(c, (x, ry + sc(31), slot_w - sc(6)), tag, pct, blocked=bool(acct.get("blocked")))


def _draw_use_or_active(c: _Canvas, acct: dict[str, Any], right_x: int, ry: int, remote_locked: bool) -> int:
    """The Use button (or the "active" tag) at the right of a row; returns the new right edge."""
    sc = c.sc
    if not acct.get("is_active_account") and acct.get("id") is not None:
        btn_w, btn_h = sc(38), sc(18)
        bx, by = right_x - btn_w, ry + sc(7)
        b_fill = theme.SURFACE_HOVER_BG if c.hovered == f"use:{acct.get('id')}" else (139, 92, 246, 56)
        if remote_locked:
            b_fill = (51, 65, 85, 90)
        b_outline = theme.VIOLET if not remote_locked else theme.BORDER
        c.rect(_box(bx, by, bx + btn_w, by + btn_h), radius=sc(5) * _SS, fill=b_fill, outline=b_outline, width=_SS)
        t_col = theme.TEXT_DIM if remote_locked else theme.TEXT_PRIMARY
        utw = int(c.draw.textlength("Use", font=c.f_btn))
        c.draw.text((bx * _SS + (btn_w * _SS - utw) // 2, (by + sc(3)) * _SS), "Use", font=c.f_btn, fill=t_col)
        if not remote_locked:
            c.hits.append(theme.HitRect(bx, by, btn_w, btn_h, "use_account", {"account_id": acct.get("id")}))
        return bx - sc(5)
    if acct.get("is_active_account"):
        act_w, act_h = sc(44), sc(16)
        ax, ay = right_x - act_w, ry + sc(8)
        c.rect(_box(ax, ay, ax + act_w, ay + act_h), radius=sc(4) * _SS, fill=(45, 212, 191, 40), outline=theme.BORDER_ACTIVE, width=_SS)
        c.draw.text(((ax + sc(7)) * _SS, (ay + sc(2)) * _SS), "active", font=c.f_btn, fill=theme.TEAL)
        return ax - sc(5)
    return right_x


def _draw_chip(c: _Canvas, text: str, place: tuple[int, int, int, int], fill, color) -> int:
    """A small badge left of *right_x*; *place* is (right_x, row y, min width, text inset).

    The badge grows to fit its text ("12 live" overflowed a fixed width).
    """
    right_x, ry, min_width, inset = place
    sc = c.sc
    width = max(min_width, int(c.draw.textlength(text, font=c.f_btn)) // _SS + 2 * inset)
    c.chip_w = width
    x, y = right_x - width, ry + sc(8)
    c.rect(_box(x, y, x + width, y + sc(16)), radius=sc(4) * _SS, fill=fill)
    c.draw.text(((x + inset) * _SS, (y + sc(2)) * _SS), text, font=c.f_btn, fill=color)
    return x - sc(5)


def _draw_footer(c: _Canvas, swap: dict[str, Any], remote_locked: bool) -> None:
    sc, pad = c.sc, c.sc(12)
    fy = c.h_log - sc(44)
    c.rect((0, fy * _SS, c.w - 1, c.h - 1), radius=sc(12) * _SS, fill=theme.SURFACE_BG, outline=theme.BORDER, width=_SS)
    paused, enabled = bool(swap.get("paused")), bool(swap.get("enabled"))
    if paused:
        st_txt, st_col = _pause_label(swap.get("pause_remaining_seconds")), theme.YELLOW
    elif enabled:
        st_txt, st_col = "Swap ON", theme.GREEN
    else:
        st_txt, st_col = "Swap OFF", theme.TEXT_MUTED
    c.draw.text((pad * _SS, (fy + sc(15)) * _SS), st_txt, font=c.f_btn, fill=st_col)

    nt = swap.get("next_target")
    if isinstance(nt, dict) and (nt.get("label") or nt.get("email")):
        name = theme.drawable_label(str(nt.get("label") or nt.get("email")), nt.get("email"), c.f_sub)
        nt_label = _truncate(c.draw, f"Next: {name}", c.f_sub, sc(110) * _SS)
        c.draw.text(((pad + sc(66)) * _SS, (fy + sc(15)) * _SS), nt_label, font=c.f_sub, fill=theme.TEXT_DIM)

    dash_w, btn_h = sc(68), sc(24)
    dx, dy = c.w_log - pad - dash_w, fy + sc(10)
    _draw_footer_button(c, "Dashboard", (dx, dy, dash_w, btn_h), "open_dashboard", (theme.TEAL, (45, 212, 191, 32), theme.BORDER_ACTIVE))
    if (enabled or paused) and not remote_locked:
        sw_w = sc(56 if paused else 70)
        _draw_footer_button(
            c, "Resume" if paused else "Pause 30m", (dx - sc(6) - sw_w, dy, sw_w, btn_h), "toggle_pause",
            (theme.TEXT_PRIMARY, (255, 255, 255, 22), theme.BORDER_LIGHT),
        )


def _draw_footer_button(c: _Canvas, label: str, place: tuple[int, int, int, int], action: str, colors) -> None:
    """A footer button; *place* is (x, y, w, h) and *colors* (text, fill, outline)."""
    x, y, w, h = place
    text_col, fill, outline = colors
    fill = theme.SURFACE_HOVER_BG if c.hovered == action else fill
    c.rect(_box(x, y, x + w, y + h), radius=c.sc(6) * _SS, fill=fill, outline=outline, width=_SS)
    tw = int(c.draw.textlength(label, font=c.f_btn))
    c.draw.text((x * _SS + (w * _SS - tw) // 2, (y + c.sc(6)) * _SS), label, font=c.f_btn, fill=text_col)
    c.hits.append(theme.HitRect(x, y, w, h, action))


def _draw_mini_bar(c: _Canvas, place: tuple[int, int, int], label: str, pct_val, *, blocked: bool = False) -> None:
    """One usage bar; *place* is (x, y, width) in logical pixels.

    The color is the dashboard's (``usage_color_class``); a blocked account
    is red at any percent, as on every other surface.
    """
    x, y, width = place
    sc = c.sc
    c.draw.text((x * _SS, y * _SS), label, font=c.f_mono, fill=theme.TEXT_DIM)
    num = finite_number(pct_val)
    if c.stale:
        col = theme.TEXT_UNKNOWN
    else:
        col = theme.RED if blocked else theme.status_color(usage_color_class(num))
    bar_x, bar_w = x + sc(20), max(sc(24), width - sc(52))
    bar_y, bar_h = y + sc(4), sc(5)
    c.rect(_box(bar_x, bar_y, bar_x + bar_w, bar_y + bar_h), radius=max(2, (bar_h * _SS) // 2), fill=theme.BAR_TRACK)
    if num is not None and num > 0:
        fill_w = max(sc(3), int(round(bar_w * min(100.0, num) / 100.0)))
        c.rect(_box(bar_x, bar_y, bar_x + fill_w, bar_y + bar_h), radius=max(2, (bar_h * _SS) // 2), fill=col)
    pct_col = theme.TEXT_DIM if c.stale else theme.TEXT_PRIMARY
    c.draw.text(((bar_x + bar_w + sc(6)) * _SS, y * _SS), _pct_str(pct_val), font=c.f_mono, fill=pct_col)
