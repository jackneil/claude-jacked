"""Shared overlay settings, quick-control context, and account list builder.

Enriches ``/api/menubar-summary`` for the interactive ``/panel``, the Windows
native floating Mini-HUD + Flyout, and the macOS NSPanel HUD so all surfaces
read one consistent backend snapshot without extra round trips.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import status
from fastapi.responses import JSONResponse

from jacked.service.menubar_summary import safe_account_view, summarize_account
from jacked.service.pill_text import finite_number

logger = logging.getLogger(__name__)

PILL_MODES = ("active", "worst", "icon")
OVERLAY_SETTING_KEYS = (
    "menubar_pill_mode",
    "desktop_overlay_enabled",
    "desktop_alerts_enabled",
)
_BOOL_SETTING_DEFAULTS = {
    "desktop_overlay_enabled": True,
    "desktop_alerts_enabled": True,
}


def _decode_setting(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return raw
    return raw


def _coerce_bool(raw: Any, default: bool) -> bool:
    val = _decode_setting(raw)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    return default


def read_overlay_settings(db) -> dict[str, Any]:
    """Return normalized overlay and pill-mode settings from *db*."""
    raw_mode = _decode_setting(db.get_setting("menubar_pill_mode")) if db else None
    pill_mode = raw_mode if isinstance(raw_mode, str) and raw_mode in PILL_MODES else "active"
    raw_overlay = db.get_setting("desktop_overlay_enabled") if db else None
    raw_alerts = db.get_setting("desktop_alerts_enabled") if db else None
    return {
        "menubar_pill_mode": pill_mode,
        "desktop_overlay_enabled": _coerce_bool(raw_overlay, True),
        "desktop_alerts_enabled": _coerce_bool(raw_alerts, True),
    }


def validate_overlay_setting(key: str, value: Any) -> Any:
    """Validate an overlay setting value or raise ``ValueError``."""
    if key == "menubar_pill_mode":
        if not isinstance(value, str) or value not in PILL_MODES:
            raise ValueError(
                f"menubar_pill_mode must be one of: {', '.join(PILL_MODES)}"
            )
        return value
    if key in _BOOL_SETTING_DEFAULTS:
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be a boolean")
        return value
    return value


def validate_setting_response(key: str, value: Any) -> Optional[JSONResponse]:
    """Return a 422 JSONResponse if *key* is an invalid overlay setting."""
    if key not in OVERLAY_SETTING_KEYS:
        return None
    try:
        validate_overlay_setting(key, value)
    except ValueError as exc:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"error": {"message": str(exc), "code": "INVALID_OVERLAY_SETTING"}},
        )
    return None


def apply_overlay_settings(db, updates: dict[str, Any]) -> dict[str, Any]:
    """Validate and persist a batch of overlay setting updates."""
    validated: dict[str, Any] = {}
    for key, val in updates.items():
        if key not in OVERLAY_SETTING_KEYS:
            raise ValueError(f"Unknown overlay setting: {key}")
        validated[key] = validate_overlay_setting(key, val)
    for key, val in validated.items():
        db.set_setting(key, json.dumps(val))
    return read_overlay_settings(db)


def _emit_event(request, topic: str, payload: dict[str, Any]) -> None:
    app = getattr(request, "app", None)
    ws = getattr(getattr(app, "state", None), "ws_registry", None)
    if ws is not None and hasattr(ws, "broadcast_threadsafe"):
        ws.broadcast_threadsafe(topic, payload)
        return
    if ws is not None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and not loop.is_closed():
            loop.create_task(ws.broadcast(topic, payload))
            return
    from jacked import desktop_events

    desktop_events.publish(topic, payload)


def on_setting_updated(request, key: str, value: Any) -> None:
    """Publish ``settings_updated`` to desktop overlays and connected WebSockets."""
    if key not in OVERLAY_SETTING_KEYS and key != "color_theme":
        return
    _emit_event(request, "settings_updated", {"key": key, "value": value})


def on_swap_pause_changed(
    request, *, paused: bool, paused_until: Optional[str]
) -> None:
    """Bump local usage events and push auto-swap pause state changes."""
    from jacked import usage_events

    usage_events.bump()
    topic = "auto_swap_paused" if paused else "auto_swap_resumed"
    _emit_event(request, topic, {"paused": paused, "paused_until": paused_until})


def _auto_swap_context(db, rows: list[dict], active_id: Optional[int]) -> dict[str, Any]:
    enabled = _coerce_bool(db.get_setting("auto_swap_enabled"), False)
    paused_until = db.get_setting("auto_swap_paused_until") or None
    if isinstance(paused_until, str):
        paused_until = paused_until.strip('"') or None

    paused = False
    remaining_s = 0
    if paused_until:
        try:
            ends = datetime.fromisoformat(str(paused_until).replace("Z", "+00:00"))
            if ends.tzinfo is not None:
                delta = (ends - datetime.now(timezone.utc)).total_seconds()
                if delta > 0:
                    paused = True
                    remaining_s = int(delta)
        except (ValueError, TypeError):
            paused = False

    next_target = None
    if active_id is not None and rows:
        try:
            from jacked.web.auto_swap import pick_best_target

            start = (db.get_setting("window_keeper_active_start") or "06:00").strip('"')
            end = (db.get_setting("window_keeper_active_end") or "23:00").strip('"')
            target = pick_best_target(rows, active_id, active_start=start, active_end=end)
            if target:
                next_target = _compact_target(target)
        except Exception as exc:  # noqa: BLE001 - best-effort preview only
            logger.debug("Computing next swap target failed (%s)", type(exc).__name__)

    return {
        "enabled": enabled,
        "paused": paused,
        "paused_until": paused_until if paused else None,
        "pause_remaining_seconds": remaining_s,
        "next_target": next_target,
    }


def _compact_target(row: dict) -> dict[str, Any]:
    from jacked.usage_plans import clean_label

    label = clean_label(row.get("display_name")) or row.get("email") or ""
    return {
        "id": row.get("id"),
        "email": row.get("email"),
        "label": label,
        "five_hour": finite_number(row.get("cached_usage_5h")),
        "seven_day": finite_number(row.get("cached_usage_7d")),
    }


def _session_counts_by_account(db) -> dict[int, int]:
    counts: dict[int, set[str]] = {}
    try:
        sessions = db.get_active_sessions() or []
    except Exception:
        return {}
    for row in sessions:
        acct_id = row.get("account_id")
        sid = row.get("session_id")
        if acct_id is not None and sid:
            counts.setdefault(int(acct_id), set()).add(str(sid))
    return {acct_id: len(sids) for acct_id, sids in counts.items()}


def _needs_reauth(row: dict) -> bool:
    if row.get("validation_status") in ("invalid", "expired"):
        return True
    if row.get("cc_refresh_failure_type") == "invalid_grant":
        return True
    raw_keeper = row.get("keeper_state")
    if not raw_keeper:
        return False
    try:
        from jacked.web.database import Database

        parsed = Database.parse_keeper_state(raw_keeper) or {}
        return parsed.get("last_status") == "needs_reauth"
    except Exception:
        return False


def build_menubar_context(
    db,
    rows: list[dict],
    active_id: Optional[int],
    *,
    remote_locked: bool = False,
) -> dict[str, Any]:
    """Build extended quick-control & overlay context from *db* and *rows*."""
    from jacked.usage_plans import clean_label

    settings = read_overlay_settings(db)
    session_counts = _session_counts_by_account(db)
    active_ids_by_provider: dict[str, Optional[int]] = {"claude": active_id}
    for prov in ("codex", "grok", "antigravity"):
        try:
            active_ids_by_provider[prov] = db.get_active_account_id(provider=prov)
        except Exception:
            active_ids_by_provider[prov] = None

    compact_accounts: list[dict[str, Any]] = []
    for row in rows:
        if not row or row.get("is_deleted") or row.get("is_active") is False:
            continue
        acct_id = row.get("id")
        provider = (row.get("provider") or "claude").lower()
        summary = summarize_account(row)
        view = safe_account_view(row)
        plan_label = view.plan.label if view is not None else None
        is_act = acct_id is not None and acct_id == active_ids_by_provider.get(provider)
        compact_accounts.append({
            "id": acct_id,
            "provider": provider,
            "email": row.get("email"),
            "display_name": clean_label(row.get("display_name")),
            "label": clean_label(row.get("display_name")) or row.get("email") or "",
            "plan": plan_label or row.get("subscription_type"),
            "five_hour": summary["five_hour"] if summary else None,
            "seven_day": summary["seven_day"] if summary else None,
            "resets_at_5h": row.get("cached_5h_resets_at"),
            "resets_at_7d": row.get("cached_7d_resets_at"),
            "color": summary["color"] if summary else "green",
            "validation_status": row.get("validation_status") or "unknown",
            "is_active_account": is_act,
            "needs_reauth": _needs_reauth(row),
            "live_session_count": session_counts.get(int(acct_id), 0) if acct_id is not None else 0,
        })

    return {
        "auto_swap": _auto_swap_context(db, rows, active_id),
        "accounts": compact_accounts,
        "pill_mode": settings["menubar_pill_mode"],
        "overlay_enabled": settings["desktop_overlay_enabled"],
        "alerts_enabled": settings["desktop_alerts_enabled"],
        "remote_locked": remote_locked,
    }
