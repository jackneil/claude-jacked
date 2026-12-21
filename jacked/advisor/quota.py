"""Quota policy for optional advice, independent of normal account switching."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

from jacked.providers import is_claude
from jacked.service.per_model import parse_per_model
from jacked.service.per_model_sources import _epoch_to_iso
from jacked.service.pill_text import finite_number, percent_reading
from jacked.service.usage_block import usage_block
from jacked.service.usage_pacing import parse_reset_ts
from jacked.usage_plans import account_view, raw_usage

_MAX_AGE = 15 * 60
_RESERVE_AT = 90
_RESET_SOON = timedelta(hours=1)

_Window = tuple[str, object, object]  # label, used percentage, reset


def _fresh(stamp: object, now: float) -> bool:
    read_at = finite_number(stamp)
    return read_at is not None and 0 <= now - read_at <= _MAX_AGE


def _idle(raw: dict, key: str) -> bool:
    """Claude clears an explicitly idle window, including its read stamp."""
    if key not in raw:
        return False
    value = raw[key]
    return value is None or (
        isinstance(value, dict)
        and value.get("utilization") is None
        and value.get("resets_at") is None
    )


def _windows(row: dict, raw: dict, now: float) -> Iterator[_Window]:
    view = account_view(row, raw)
    for slot, key, state in (
        ("5h", "five_hour", view.session.state),
        ("7d", "seven_day", view.weekly_state),
    ):
        if state == "absent":
            continue
        pct = row.get(f"cached_usage_{slot}")
        if pct is None and is_claude(row) and _idle(raw, key):
            yield slot, 0, None
            continue
        # A partial response stamps the row even if it retained an old percent.
        if state != "present" or not _fresh(row.get(f"cached_{slot}_read_at"), now):
            yield slot, None, None
            return
        reset = row.get(f"cached_{slot}_resets_at")
        if (percent_reading(pct) or 0) >= _RESERVE_AT:
            # Some writers retain the previous reset when a response omits
            # it. Only the latest payload can grant the near-reset exception.
            if parse_reset_ts(reset) != _reported_reset(raw, key):
                reset = None
        yield slot, pct, reset


def _reported_reset(raw: dict, key: str) -> datetime | None:
    if "rateLimits" in raw:
        from jacked.codex.usage import normalize_rate_limits

        raw = normalize_rate_limits(raw)
    return parse_reset_ts((raw.get(key) or {}).get("resets_at"))


def _additional_windows(raw: dict) -> Iterator[_Window]:
    """Inspect both slots per group. The dashboard shows just one per model."""
    for limit_id, entry in (raw.get("rateLimitsByLimitId") or {}).items():
        if limit_id == "codex" and not entry.get("limitName"):
            # A shortened copy of the overall limit can omit its reset.
            continue
        for key in ("primary", "secondary"):
            window = entry.get(key)
            if window is not None:
                yield (
                    "model",
                    window.get("usedPercent"),
                    _epoch_to_iso(window.get("resetsAt")),
                )
    for entry in raw.get("additional_rate_limits") or []:
        group = entry["rate_limit"]
        for key in ("primary_window", "secondary_window"):
            window = group.get(key)
            if window is not None:
                yield "model", window.get("utilization"), window.get("resets_at")

    for limit in raw.get("limits") or []:
        kind = limit.get("kind")
        if kind == "weekly_scoped":
            yield "model", limit.get("percent"), limit.get("resets_at")
        elif kind in ("session", "weekly_all") and "percent" in limit:
            # A partial Claude refresh can update limits while retaining
            # older column values. Either observation can protect the plan.
            slot, key = (
                ("5h", "five_hour") if kind == "session" else ("7d", "seven_day")
            )
            reset = limit.get("resets_at")
            current = raw.get(key) or {}
            if reset is None and current.get("utilization") == limit["percent"]:
                reset = current.get("resets_at")
            yield slot, limit["percent"], reset
    legacy = {k: v for k, v in raw.items() if k.startswith("seven_day_")}
    for limit in parse_per_model(legacy):
        yield "model", limit["utilization"], limit["resets_at"]


def assess(row: dict, now: datetime) -> tuple[float | None, str]:
    """Return the highest applicable use or a reason to skip this subscription."""
    if not row.get("is_active", True) or row.get("is_deleted"):
        return None, "Inactive account"
    if row.get("validation_status") == "invalid":
        return None, "Invalid login"
    epoch = now.timestamp()
    if not _fresh(row.get("usage_cached_at"), epoch):
        return None, "Missing or stale usage"
    try:
        raw = raw_usage(row)
        if not raw:
            return None, "Missing usage details"
        if usage_block(raw, now=epoch):
            return None, "Provider has blocked usage"
        overall = list(_windows(row, raw, epoch))
        if not overall:
            return None, "No usage windows"
        worst = 0.0
        for label, value, when in [*overall, *_additional_windows(raw)]:
            pct = percent_reading(value)
            if pct is None or pct < 0:
                return None, f"Missing or stale {label} usage"
            if pct >= 100:
                return None, f"{label} quota exhausted"
            reset = parse_reset_ts(when)
            if when is not None and (reset is None or reset <= now):
                return None, f"Invalid or expired {label} reset"
            if pct >= _RESERVE_AT and (reset is None or reset - now > _RESET_SOON):
                return (
                    None,
                    f"{label} is {pct:g}% used without a reset in the next hour",
                )
            worst = max(worst, pct)
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
    ):
        return None, "Unreadable usage details"
    return worst, f"Highest usage is {worst:g}%"
