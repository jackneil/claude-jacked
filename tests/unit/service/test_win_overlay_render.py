"""Cross-platform renderer and premultiplied BGRA math tests for win_overlay."""

from __future__ import annotations

import time

from PIL import Image

from jacked.service.win_overlay.flyout_renderer import render_flyout
from jacked.service.win_overlay.pill_renderer import render_pill
from jacked.service.win_overlay.theme import hit_test, rgba_to_premultiplied_bgra
from jacked.service.win_overlay.toast_renderer import (
    HIGH_SIGNAL_TOAST_TOPICS,
    build_toast_spec,
    render_toast,
)


def _sample_summary(*, pill_mode="active", remote_locked=False, paused=False):
    return {
        "pill_mode": pill_mode,
        "remote_locked": remote_locked,
        "active": {
            "account_id": 1,
            "email": "jack@jackmd.com",
            "five_hour": 38.0,
            "seven_day": 19.0,
            "color": "green",
            "next_refresh_at": int(time.time()) + 180,
        },
        "worst": {
            "account_id": 2,
            "email": "work@acme.dev",
            "five_hour": 84.0,
            "seven_day": 62.0,
            "color": "yellow",
        },
        "auto_swap": {
            "enabled": True,
            "paused": paused,
            "pause_remaining_seconds": 1500 if paused else 0,
            "next_target": {"id": 3, "label": "codex-pro", "five_hour": 6.0},
        },
        "accounts": [
            {
                "id": 1, "provider": "claude", "email": "jack@jackmd.com",
                "label": "jack@jackmd.com", "five_hour": 38.0, "seven_day": 19.0,
                "is_active_account": True, "needs_reauth": False, "live_session_count": 2,
            },
            {
                "id": 2, "provider": "claude", "email": "work@acme.dev",
                "label": "Work Team", "five_hour": 84.0, "seven_day": 62.0,
                "is_active_account": False, "needs_reauth": True, "live_session_count": 0,
            },
            {
                "id": 3, "provider": "codex", "email": "dev@openai.com",
                "label": "dev@openai.com", "five_hour": 6.0, "seven_day": 14.0,
                "is_active_account": False, "needs_reauth": False, "live_session_count": 1,
            },
        ],
    }


def test_rgba_to_premultiplied_bgra_exact_math():
    img = Image.new("RGBA", (3, 1))
    img.putpixel((0, 0), (200, 100, 50, 0))
    img.putpixel((1, 0), (200, 100, 50, 128))
    img.putpixel((2, 0), (200, 100, 50, 255))
    raw = rgba_to_premultiplied_bgra(img)
    assert len(raw) == 12
    # Pixel 0: alpha=0 -> BGRA = (0, 0, 0, 0)
    assert tuple(raw[0:4]) == (0, 0, 0, 0)
    # Pixel 1: half alpha -> rounded premultiplied B,G,R,A
    assert raw[7] == 128
    assert raw[4] == (50 * 128 + 127) // 255
    assert raw[5] == (100 * 128 + 127) // 255
    assert raw[6] == (200 * 128 + 127) // 255
    # Pixel 2: opaque -> B,G,R,255
    assert tuple(raw[8:12]) == (50, 100, 200, 255)


def test_render_pill_modes_hover_and_dimmed():
    for mode in ("active", "worst", "icon"):
        img, hits = render_pill(_sample_summary(pill_mode=mode))
        assert img.mode == "RGBA"
        assert img.size[0] >= 28 and img.size[1] >= 26
        assert img.getchannel("A").getbbox() is not None
        assert hits and hits[0].action == "toggle_flyout"

    bright, _ = render_pill(_sample_summary(), dimmed=False)
    dimmed, _ = render_pill(_sample_summary(), dimmed=True, hovered=False)
    hovered_dim, _ = render_pill(_sample_summary(), dimmed=True, hovered=True)
    assert dimmed.getchannel("A").getextrema()[1] < bright.getchannel("A").getextrema()[1]
    assert hovered_dim.getchannel("A").getextrema()[1] == bright.getchannel("A").getextrema()[1]


def test_render_flyout_hit_rects_and_remote_lock():
    img, hits = render_flyout(_sample_summary(remote_locked=False))
    assert img.size[0] > 300 and img.size[1] > 180
    actions = {h.action for h in hits}
    assert {"close", "use_account", "toggle_pause", "open_dashboard"}.issubset(actions)
    use_hits = [h for h in hits if h.action == "use_account"]
    assert len(use_hits) == 2
    first_use = use_hits[0]
    found = hit_test(hits, first_use.x + 4, first_use.y + 4)
    assert found is first_use and found.payload["account_id"] in (2, 3)

    _, locked_hits = render_flyout(_sample_summary(remote_locked=True))
    locked_actions = {h.action for h in locked_hits}
    assert "use_account" not in locked_actions
    assert "toggle_pause" not in locked_actions
    assert "open_dashboard" in locked_actions


def test_toast_filtering_zero_em_dashes_and_render():
    assert build_toast_spec("usage_poll_updated", {}) is None
    assert build_toast_spec("unrelated_event", {}) is None
    for topic in sorted(HIGH_SIGNAL_TOAST_TOPICS):
        spec = build_toast_spec(
            topic,
            {
                "to_label": "work@acme.dev",
                "from_account_id": 1,
                "account_id": 2,
                "email": "extra@acme.dev",
                "reason": "5h at 91%",
            },
        )
        assert spec is not None
        assert "\u2014" not in spec["title"]
        assert "\u2014" not in spec["subtitle"]
        img, hits = render_toast(spec, progress=0.6)
        assert img.getchannel("A").getbbox() is not None
        assert any(h.action == "dismiss_toast" for h in hits)
