"""2x-supersampled renderer for 4-second high-signal corner HUD toasts."""

from __future__ import annotations

from typing import Any, Optional

from PIL import Image, ImageDraw

from jacked.service.win_overlay import theme

_SS = 2

HIGH_SIGNAL_TOAST_TOPICS = frozenset({
    "auto_swap_triggered",
    "all_accounts_exhausted",
    "auto_swap_stall",
    "expiring_with_stranded_capacity",
    "auto_swap_failed",
})


def notice_spec(title: str, message: str) -> dict[str, Any]:
    """A toast that answers the user's own HUD click (a refused switch, say).

    It stays 8 s, twice an event toast: it carries the fix, which takes
    longer to read.

    >>> spec = notice_spec("Switch failed", "Locked for remote access.")
    >>> spec["notice"], spec["title"], spec["actions"], spec["duration"]
    (True, 'Switch failed', [], 8.0)
    """
    return {
        "topic": "notice",
        "accent": theme.RED,
        "icon": "warn",
        "title": title,
        "subtitle": message,
        "actions": [],
        "notice": True,
        "duration": 8.0,
    }


def _drain_advisor_spec(d: dict[str, Any], active_ids: frozenset) -> dict[str, Any]:
    """The 7-day drain advisor: an account resets soon with weekly capacity unused.

    >>> spec = _drain_advisor_spec({"account_id": 4, "email": "b@x.com"}, frozenset({4}))
    >>> spec["title"], [a["label"] for a in spec["actions"]]
    ('Weekly capacity expiring unused', ['Open Panel'])
    >>> [a["label"] for a in _drain_advisor_spec({"account_id": 4}, frozenset({1}))["actions"]]
    ['Switch now', 'Open Panel']
    """
    label = d.get("email") or d.get("label") or "Another account"
    actions = []
    # "Switch now" to the account already in use would do nothing.
    if d.get("account_id") is not None and d["account_id"] not in active_ids:
        actions.append({
            "label": "Switch now",
            "action": "use_account",
            "payload": {"account_id": d["account_id"]},
        })
    actions.append({"label": "Open Panel", "action": "open_panel", "payload": {}})
    return {
        "topic": "expiring_with_stranded_capacity",
        "accent": theme.YELLOW,
        "icon": "arrow",
        "title": "Weekly capacity expiring unused",
        "subtitle": f"{label} resets soon with weekly capacity left.",
        "actions": actions,
    }


def _auto_swap_spec(d: dict[str, Any]) -> dict[str, Any]:
    target = d.get("to_label") or d.get("to_email") or "backup account"
    actions = [{"label": "Pause 30m", "action": "pause_30m", "payload": {}}]
    if d.get("from_account_id") is not None:
        actions.append({
            "label": "Switch back",
            "action": "use_account",
            "payload": {"account_id": d["from_account_id"]},
        })
    return {
        "topic": "auto_swap_triggered",
        "accent": theme.TEAL,
        "icon": "bolt",
        "title": f"Auto-swapped to {target}",
        # for a display name the HUD font cannot draw (CJK, emoji)
        "title_fallback": f"Auto-swapped to {d['to_email']}" if d.get("to_email") else None,
        "subtitle": str(d.get("reason") or "Usage threshold reached"),
        "actions": actions,
    }


def build_toast_spec(
    topic: str,
    payload: Optional[dict[str, Any]] = None,
    *,
    active_ids: frozenset = frozenset(),
) -> Optional[dict[str, Any]]:
    """Map high-signal desktop event *topic* into a toast spec, or return None.

    *active_ids* are the accounts in use now: no toast offers to switch to one.
    """
    if topic not in HIGH_SIGNAL_TOAST_TOPICS:
        return None
    d = payload or {}
    if topic == "auto_swap_triggered":
        return _auto_swap_spec(d)
    if topic == "all_accounts_exhausted":
        return {
            "topic": topic,
            "accent": theme.RED,
            "icon": "warn",
            "title": "All accounts near limit",
            "subtitle": "No healthy swap target has headroom right now.",
            "actions": [{"label": "Open Panel", "action": "open_panel", "payload": {}}],
        }
    if topic == "auto_swap_stall":
        return {
            "topic": topic,
            "accent": theme.RED,
            "icon": "warn",
            "title": "Auto-swap stalled",
            "subtitle": str(d.get("reason") or "Check credentials or open Dashboard."),
            "actions": [{"label": "Dashboard", "action": "open_dashboard", "payload": {}}],
        }
    if topic == "expiring_with_stranded_capacity":
        return _drain_advisor_spec(d, active_ids)
    return {
        "topic": topic,
        "accent": theme.RED,
        "icon": "warn",
        "title": "Auto-swap failed",
        "subtitle": str(d.get("reason") or "Switch did not complete. Open Dashboard to inspect."),
        "actions": [{"label": "Dashboard", "action": "open_dashboard", "payload": {}}],
    }


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    s = text
    while len(s) > 4 and draw.textlength(s + "...", font=font) > max_w:
        s = s[:-1]
    return s + "..."


def _two_lines(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    """*text* on up to two lines, broken at a space; the second is cut short.

    A notice says what went wrong and what to do; one cut line lost the fix.
    """
    if draw.textlength(text, font=font) <= max_w:
        return text
    words, first = text.split(" "), ""
    while words and draw.textlength((first + " " + words[0]).strip(), font=font) <= max_w:
        first = (first + " " + words.pop(0)).strip()
    if not first or not words:
        return _wrap_text(draw, text, font, max_w)
    return first + "\n" + _wrap_text(draw, " ".join(words), font, max_w)


class _Toast:
    """One toast being drawn: the supersampled image, its scale and its hit list."""

    def __init__(self, w_log: int, h_log: int, scale: float, hovered: Optional[str]) -> None:
        self.w_log, self.h_log, self.scale, self.hovered = w_log, h_log, scale, hovered
        self.img = Image.new("RGBA", (w_log * _SS, h_log * _SS), (0, 0, 0, 0))
        self.hits: list[theme.HitRect] = []

    def sc(self, px: int) -> int:
        return max(1, int(round(px * self.scale)))

    def rect(self, box: tuple[int, int, int, int], radius: int, fill, outline=None, width: int = 1) -> None:
        theme.composite_rounded_rect(self.img, box, radius=radius, fill=fill, outline=outline, width=width)

    @property
    def draw(self) -> ImageDraw.ImageDraw:
        return ImageDraw.Draw(self.img)


def render_toast(
    spec: dict[str, Any],
    *,
    progress: float = 1.0,
    scale: float = 1.0,
    hovered_action: Optional[str] = None,
) -> tuple[Image.Image, list[theme.HitRect]]:
    """Render one corner HUD toast and return ``(rgba_image, hit_rects)``."""
    actions = list(spec.get("actions") or [])
    sc = _Toast(0, 0, scale, None).sc
    t = _Toast(sc(332), sc(96 if actions else 70), scale, hovered_action)
    accent = spec.get("accent") or theme.TEAL
    w, h = t.w_log * _SS, t.h_log * _SS
    t.rect((0, 0, w - 1, h - 1), radius=sc(10) * _SS, fill=theme.GLASS_BG, outline=theme.BORDER_LIGHT, width=_SS)
    stripe_w = sc(4) * _SS  # left accent stripe
    t.rect((sc(2) * _SS, sc(8) * _SS, sc(2) * _SS + stripe_w, h - sc(10) * _SS), radius=stripe_w // 2, fill=accent)

    close_x = _draw_icon_and_close(t, str(spec.get("icon") or "bolt"), accent)
    _draw_text(t, spec, close_x)
    if actions:
        _draw_actions(t, actions)
    _draw_progress(t, progress, accent)
    return t.img.resize((t.w_log, t.h_log), Image.Resampling.LANCZOS), t.hits


def _draw_icon_and_close(t: _Toast, icon: str, accent) -> int:
    """The topic icon and the close button; returns the close button's x."""
    sc = t.sc
    icon_x, icon_y, icon_sz = sc(14), sc(13), sc(12)
    theme.draw_icon(
        t.draw, icon,
        (icon_x * _SS, icon_y * _SS, (icon_x + icon_sz) * _SS, (icon_y + icon_sz) * _SS),
        accent, stroke=_SS,
    )
    close_x, close_y, close_sz = t.w_log - sc(26), sc(8), sc(18)
    if t.hovered == "dismiss_toast":
        t.rect(
            (close_x * _SS, close_y * _SS, (close_x + close_sz) * _SS, (close_y + close_sz) * _SS),
            radius=sc(5) * _SS, fill=theme.SURFACE_HOVER_BG,
        )
    theme.draw_icon(
        t.draw, "close",
        ((close_x + sc(4)) * _SS, (close_y + sc(4)) * _SS, (close_x + sc(14)) * _SS, (close_y + sc(14)) * _SS),
        theme.TEXT_MUTED, stroke=_SS,
    )
    t.hits.append(theme.HitRect(close_x, close_y, close_sz, close_sz, "dismiss_toast"))
    return close_x


def _draw_text(t: _Toast, spec: dict[str, Any], close_x: int) -> None:
    sc, draw = t.sc, t.draw
    f_title = theme.load_font(sc(12) * _SS, "semibold")
    f_sub = theme.load_font(sc(11) * _SS, "regular")
    text_x = sc(32)
    max_txt_w = (close_x - text_x - sc(6)) * _SS
    raw_title = theme.drawable_label(str(spec.get("title") or ""), spec.get("title_fallback"), f_title)
    title = _wrap_text(draw, raw_title, f_title, max_txt_w)
    # The second line takes the room the buttons would: only without them.
    fit = _wrap_text if spec.get("actions") else _two_lines
    sub = fit(draw, str(spec.get("subtitle") or ""), f_sub, max_txt_w)
    draw.text((text_x * _SS, sc(10) * _SS), title, font=f_title, fill=theme.TEXT_PRIMARY)
    draw.multiline_text((text_x * _SS, sc(29) * _SS), sub, font=f_sub, fill=theme.TEXT_MUTED, spacing=sc(2) * _SS)


def _draw_actions(t: _Toast, actions: list[dict[str, Any]]) -> None:
    sc = t.sc
    f_btn = theme.load_font(sc(10) * _SS, "semibold")
    bx, by, bh = sc(32), sc(54), sc(24)
    for act in actions:
        lbl = str(act.get("label") or "")
        bw = max(sc(64), int(t.draw.textlength(lbl, font=f_btn) // _SS) + sc(18))
        a_key = str(act.get("action") or "")
        fill = theme.SURFACE_HOVER_BG if t.hovered == a_key else theme.SURFACE_BG
        t.rect(
            (bx * _SS, by * _SS, (bx + bw) * _SS, (by + bh) * _SS),
            radius=sc(6) * _SS, fill=fill, outline=theme.BORDER_LIGHT, width=_SS,
        )
        t.draw.text(((bx + sc(9)) * _SS, (by + sc(5)) * _SS), lbl, font=f_btn, fill=theme.TEXT_PRIMARY)
        t.hits.append(theme.HitRect(bx, by, bw, bh, a_key, dict(act.get("payload") or {})))
        bx += bw + sc(8)


def _draw_progress(t: _Toast, progress: float, accent) -> None:
    """The bottom countdown bar."""
    sc = t.sc
    prog = max(0.0, min(1.0, float(progress)))
    bar_margin = sc(10)
    bar_w = max(1, int(round((t.w_log - bar_margin * 2) * prog)))
    if prog > 0.01:
        t.rect(
            (bar_margin * _SS, (t.h_log - sc(5)) * _SS, (bar_margin + bar_w) * _SS, (t.h_log - sc(3)) * _SS),
            radius=sc(1) * _SS, fill=accent,
        )
