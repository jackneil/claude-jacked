"""The usage resets a Codex account can still spend, from its cached payload.

``account/rateLimits/read`` answers with ``rateLimitResetCredits``:
``{"availableCount": int, "credits": [...] | null}``. The usage read stores the
whole answer in the row (``jacked/codex/usage.py``), so no request happens here.
jacked shows the count. It never spends a reset.

The types are those of the Codex protocol schema (``codex app-server
generate-json-schema``, read 2026-12-23): ``expiresAt`` is a unix time in
seconds, or null for a credit that does not expire. ``credits`` null means that
only the count is known, and the backend can cap the list, so the length of the
list is never the count. The payload is a cached reading: a listed credit can
expire after it, and then it no longer counts.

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
    """
    if not isinstance(credit, Mapping):
        return None
    status = credit.get("status")
    if isinstance(status, str) and status in _SPENT:
        return None
    expires = credit.get("expiresAt")
    if isinstance(expires, bool) or not isinstance(expires, int):
        return None
    return expires


def reset_credits(payload: Any, now: Optional[float] = None) -> Optional[dict]:
    """``{"available", "next_expires_at"}`` of a rate-limits payload, or None.

    None is no reading. Only an explicit ``availableCount`` is a count: a
    missing or unreadable one never becomes 0. A listed credit that expired
    by *now* (epoch seconds, default: the clock) leaves the count.
    ``next_expires_at`` is the soonest expiry still to come (ISO, UTC), or
    None when no credit has one.

    >>> first, second = 1798934400, 1799539200
    >>> two = {"rateLimitResetCredits": {"availableCount": 2, "credits": [
    ...     {"status": "available", "expiresAt": second},
    ...     {"status": "available", "expiresAt": first},
    ...     {"status": "redeemed", "expiresAt": 1798000000}]}}
    >>> reset_credits(two, now=first - 1)
    {'available': 2, 'next_expires_at': '2027-01-03T00:00:00+00:00'}
    >>> reset_credits(two, now=first)
    {'available': 1, 'next_expires_at': '2027-01-10T00:00:00+00:00'}
    >>> reset_credits(two, now=second)
    {'available': 0, 'next_expires_at': None}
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
    >>> answers = [reset_credits({"rateLimitResetCredits": {"availableCount": 1, "credits": c}}, now=5)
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
    ahead = [e for e in expiries if e > now]
    return {
        "available": max(0, count - (len(expiries) - len(ahead))),
        "next_expires_at": _epoch_to_iso(min(ahead, default=None)),
    }


def reset_credits_of_row(row: Mapping, now: Optional[float] = None) -> Optional[dict]:
    """The reset credits of an account row, or None (always None off Codex).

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
    return reset_credits(raw_usage(row), now)
