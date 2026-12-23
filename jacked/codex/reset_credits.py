"""The usage resets a Codex account can still spend, from its cached payload.

``account/rateLimits/read`` answers with ``rateLimitResetCredits``:
``{"availableCount": int, "credits": [...] | null}``. The usage read stores the
whole answer in the row (``jacked/codex/usage.py``), so no request happens here.
jacked shows the count. It never spends a reset.

The types are those of the Codex protocol schema (``codex app-server
generate-json-schema``, read 2026-12-23): ``expiresAt`` is a unix time in
seconds, or null for a credit that does not expire. ``credits`` null means that
only the count is known, and the backend can cap the list, so the length of the
list is never the count. The payload is a cached reading, and its count was right
at that time: only a listed credit that expired after it no longer counts.

The accounts list builds every row through this module, so a malformed payload
of one account must give "no reading", never an exception.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from jacked.providers import CODEX, provider_of
from jacked.service.per_model_sources import _epoch_to_iso
from jacked.usage_plans import raw_usage

# A credit in one of these states is no longer there to use.
_SPENT = frozenset({"redeeming", "redeemed"})


def _expiry(credit: Any) -> Optional[int]:
    """The expiry (epoch seconds) of a credit that was not spent, or None.

    >>> _expiry({"status": "available", "expiresAt": 1798934400})
    1798934400
    >>> _expiry({"status": "redeemed", "expiresAt": 1798934400}) is None
    True
    >>> _expiry({"expiresAt": True}) is None, _expiry("x") is None
    (True, True)

    A status of another shape is unknown, so the credit counts as not spent:

    >>> [_expiry({"status": s, "expiresAt": 5}) for s in ({}, {"a": 1}, [], ["redeemed"], None, 7)]
    [5, 5, 5, 5, 5, 5]

    0 or less is no date, so no expiry is known:

    >>> _expiry({"expiresAt": 0}) is None, _expiry({"expiresAt": -1}) is None
    (True, True)
    """
    if not isinstance(credit, Mapping):
        return None
    status = credit.get("status")
    if isinstance(status, str) and status in _SPENT:
        return None
    expires = credit.get("expiresAt")
    if isinstance(expires, bool) or not isinstance(expires, int) or expires <= 0:
        return None
    return expires


def reset_credits(payload: Any, now: Optional[float] = None, read_at: Any = None) -> Optional[dict]:
    """``{"available", "next_expires_at"}`` of a rate-limits payload, or None.

    None is no reading. Only an explicit ``availableCount`` is a count: a
    missing or unreadable one never becomes 0. A listed credit that expired
    after the reading (*read_at*) and by *now* leaves the count; with no
    reading time none does. Both are epoch seconds, and *now* defaults to the
    clock. ``next_expires_at`` is the soonest expiry still to come (ISO,
    UTC), or None when no credit has one.

    >>> first, second = 1798934400, 1799539200
    >>> two = {"rateLimitResetCredits": {"availableCount": 2, "credits": [
    ...     {"status": "available", "expiresAt": second},
    ...     {"status": "available", "expiresAt": first},
    ...     {"status": "redeemed", "expiresAt": 1798000000}]}}
    >>> reset_credits(two, now=first - 1, read_at=first - 9)
    {'available': 2, 'next_expires_at': '2027-01-03T00:00:00+00:00'}
    >>> reset_credits(two, now=first, read_at=first - 9)
    {'available': 1, 'next_expires_at': '2027-01-10T00:00:00+00:00'}
    >>> reset_credits(two, now=second, read_at=first - 9)
    {'available': 0, 'next_expires_at': None}
    >>> reset_credits(two, now=first)
    {'available': 2, 'next_expires_at': '2027-01-10T00:00:00+00:00'}

    A credit that had expired when the payload was read, or that has no
    date, takes nothing off the count:

    >>> def one(old):
    ...     rows = [{"status": "available", "expiresAt": e} for e in (old, first)]
    ...     return {"rateLimitResetCredits": {"availableCount": 1, "credits": rows}}
    >>> [reset_credits(one(old), now=first - 86400, read_at=first - 90000) for old in (first - 30 * 86400, 0, -1)] == [
    ...     {"available": 1, "next_expires_at": "2027-01-03T00:00:00+00:00"}] * 3
    True
    >>> reset_credits({"rateLimitResetCredits": {"availableCount": 1, "credits": None}})
    {'available': 1, 'next_expires_at': None}
    >>> reset_credits({"rateLimitResetCredits": {"availableCount": 0, "credits": []}})
    {'available': 0, 'next_expires_at': None}
    >>> [reset_credits(p) for p in ({}, None, {"rateLimitResetCredits": None},
    ...     {"rateLimitResetCredits": {"credits": [{"expiresAt": 1}]}},
    ...     {"rateLimitResetCredits": {"availableCount": None}},
    ...     {"rateLimitResetCredits": {"availableCount": True}},
    ...     {"rateLimitResetCredits": {"availableCount": "2"}},
    ...     {"rateLimitResetCredits": {"availableCount": -1}})]
    [None, None, None, None, None, None, None, None]

    No shape of a credit, or of the list, raises:

    >>> junk = ({}, {"a": []}, [], [[]], None, True, "x", 1.5, -1, 10**30)
    >>> rows = [r for j in junk for r in (j, {"status": j, "expiresAt": 9}, {"status": "available", "expiresAt": j})]
    >>> answers = [reset_credits({"rateLimitResetCredits": {"availableCount": 1, "credits": c}}, now=10, read_at=5)
    ...            for c in (*junk, *([r] for r in rows))]
    >>> sorted({a["available"] for a in answers})
    [0, 1]
    """
    summary = payload.get("rateLimitResetCredits") if isinstance(payload, Mapping) else None
    if not isinstance(summary, Mapping):
        return None
    count = summary.get("availableCount")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return None
    details = summary.get("credits")
    expiries = [e for e in map(_expiry, details if isinstance(details, list) else []) if e is not None]
    now = time.time() if now is None else now
    timed = isinstance(read_at, (int, float)) and not isinstance(read_at, bool) and read_at > 0
    gone = [e for e in expiries if read_at < e <= now] if timed else []
    return {
        "available": max(0, count - len(gone)),
        "next_expires_at": _epoch_to_iso(min((e for e in expiries if e > now), default=None)),
    }


def reset_credits_of_row(row: Mapping, now: Optional[float] = None) -> Optional[dict]:
    """The reset credits of an account row, or None (always None off Codex).

    ``usage_cached_at`` is the time that the payload was read.

    >>> raw = '{"rateLimitResetCredits": {"availableCount": 3, "credits": null}}'
    >>> reset_credits_of_row({"provider": "codex", "cached_usage_raw": raw})["available"]
    3
    >>> reset_credits_of_row({"provider": "claude", "cached_usage_raw": raw}) is None
    True
    >>> reset_credits_of_row({"provider": "codex", "cached_usage_raw": "garbage"}) is None
    True
    """
    if provider_of(row) != CODEX:
        return None
    return reset_credits(raw_usage(row), now, row.get("usage_cached_at"))
