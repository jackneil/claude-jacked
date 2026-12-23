"""The usage resets a Codex account can still spend, from its cached payload.

``account/rateLimits/read`` answers with ``rateLimitResetCredits``:
``{"availableCount": int, "credits": [...] | null}``. The usage read stores the
whole answer in the row (``jacked/codex/usage.py``), so no request happens here.
jacked shows the count. It never spends a reset.

The types are those of the Codex protocol schema (``codex app-server
generate-json-schema``, read 2026-12-23): ``expiresAt`` is a unix time in
seconds, or null for a credit that does not expire. ``credits`` null means that
only the count is known, and the backend can cap the list, so the length of the
list is never the count.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from jacked.providers import CODEX, provider_of
from jacked.service.per_model_sources import _epoch_to_iso
from jacked.usage_plans import raw_usage

# A credit in one of these states is no longer there to use.
_SPENT = frozenset({"redeeming", "redeemed"})


def _expiry(credit: Any) -> Optional[int]:
    """The expiry (epoch seconds) of a credit that is still there, or None.

    >>> _expiry({"status": "available", "expiresAt": 1798934400})
    1798934400
    >>> _expiry({"status": "redeemed", "expiresAt": 1798934400}) is None
    True
    >>> _expiry({"expiresAt": True}) is None, _expiry("x") is None
    (True, True)
    """
    if not isinstance(credit, Mapping) or credit.get("status") in _SPENT:
        return None
    expires = credit.get("expiresAt")
    if isinstance(expires, bool) or not isinstance(expires, int):
        return None
    return expires


def reset_credits(payload: Any) -> Optional[dict]:
    """``{"available", "next_expires_at"}`` of a rate-limits payload, or None.

    None is no reading. Only an explicit ``availableCount`` is a count: a
    missing or unreadable one never becomes 0. ``next_expires_at`` is the
    soonest expiry (ISO, UTC), or None when no credit has one.

    >>> reset_credits({"rateLimitResetCredits": {"availableCount": 2, "credits": [
    ...     {"status": "available", "expiresAt": 1799539200},
    ...     {"status": "available", "expiresAt": 1798934400},
    ...     {"status": "redeemed", "expiresAt": 1798000000}]}})
    {'available': 2, 'next_expires_at': '2027-01-03T00:00:00+00:00'}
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
    """
    summary = payload.get("rateLimitResetCredits") if isinstance(payload, Mapping) else None
    if not isinstance(summary, Mapping):
        return None
    count = summary.get("availableCount")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return None
    details = summary.get("credits")
    expiries = [_expiry(c) for c in details] if isinstance(details, list) else []
    soonest = min((e for e in expiries if e is not None), default=None)
    return {"available": count, "next_expires_at": _epoch_to_iso(soonest)}


def reset_credits_of_row(row: Mapping) -> Optional[dict]:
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
    return reset_credits(raw_usage(row))
