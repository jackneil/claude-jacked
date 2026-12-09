"""Small derived metrics the analytics endpoints compute from summed columns."""

from datetime import datetime, timezone


def cache_hit_ratio(cache_read: int, uncached_input: int, cache_create: int) -> float:
    """Share of input tokens served from cache, as a 0-1 fraction.

    The dashboard multiplies by 100 to show a percent; every endpoint sends
    the fraction so the page has one rule to apply.

    >>> cache_hit_ratio(98, 1, 1)
    0.98
    >>> cache_hit_ratio(0, 0, 0)
    0.0
    """
    total = cache_read + uncached_input + cache_create
    return round(cache_read / total, 4) if total > 0 else 0.0


def minutes_between(first: str | None, last: str | None) -> float | None:
    """Minutes from one ISO timestamp to another, or None when either is missing.

    >>> minutes_between("2026-12-08T20:00:00Z", "2026-12-08T21:30:00+00:00")
    90.0
    >>> minutes_between(None, "2026-12-08T21:30:00Z") is None
    True
    >>> minutes_between("garbage", "2026-12-08T21:30:00Z") is None
    True

    A timestamp with no offset counts as UTC, so one odd row cannot 500 the list:

    >>> minutes_between("2026-12-08T20:00:00", "2026-12-08T21:30:00Z")
    90.0
    """
    if not first or not last:
        return None
    try:
        start, end = (datetime.fromisoformat(str(t).replace("Z", "+00:00")) for t in (first, last))
    except ValueError:
        return None
    start, end = (t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in (start, end))
    return round((end - start).total_seconds() / 60, 1)
