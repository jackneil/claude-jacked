"""Published list prices for provider plans.

``jacked/data/plan_prices.json`` is separate from the usage-window catalog on
purpose. A bad price row is skipped. It cannot drop a window policy. Money is
a decimal string, never a float. A missing file means no prices.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping, Optional

logger = logging.getLogger("jacked.plan_prices")

DATA_FILE = Path(__file__).resolve().parent / "data" / "plan_prices.json"

_PERIODS = {"month": "/mo", "seat-month": "/seat/mo", "year": "/yr"}
_PUBLIC = (
    "usage_multiple",
    "compared_to",
    "multiple_scope",
    "amount",
    "currency",
    "period",
    "display",
    "note",
    "source",
    "verified_at",
)


def _text(value) -> Optional[str]:
    """A stripped string, or None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _decimal_text(amount) -> Optional[str]:
    """A non-negative decimal string, rendered without a float.

    Integral values have no decimals. ``19.99`` stays ``19.99``.

    >>> _decimal_text("200"), _decimal_text("19.99"), _decimal_text("0")
    ('200', '19.99', '0')
    >>> _decimal_text("nope"), _decimal_text("-1"), _decimal_text(20)
    (None, None, None)
    """
    if not isinstance(amount, str) or not amount.strip():
        return None
    try:
        value = Decimal(amount.strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0:
        return None
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _display(amount, currency: str, period: str, override) -> Optional[str]:
    """The card text. An explicit display wins. Otherwise format the amount.

    >>> _display("200", "USD", "month", None)
    '$200/mo'
    >>> _display("19.99", "USD", "month", None)
    '$19.99/mo'
    >>> _display("20", "USD", "seat-month", "$20/seat + usage")
    '$20/seat + usage'
    """
    shown = _text(override)
    if shown:
        return shown
    text = _decimal_text(amount) if amount is not None else None
    if text is None:
        return None
    prefix = "$" if currency == "USD" else currency + " "
    return prefix + text + _PERIODS[period]


def _accept(raw) -> Optional[dict]:
    """One usable row, or None. A bad amount drops that row only."""
    if not isinstance(raw, dict):
        return None
    provider = (_text(raw.get("provider")) or "").lower()
    subscription = (_text(raw.get("subscription_type")) or "").lower()
    source = _text(raw.get("source"))
    verified_at = _text(raw.get("verified_at"))
    if not provider or not subscription or not source or not verified_at:
        return None
    period = _text(raw.get("period")) or "month"
    if period not in _PERIODS:
        return None
    currency = (_text(raw.get("currency")) or "USD").upper()
    if len(currency) != 3 or not currency.isalpha():
        return None
    attach = raw.get("attach", True)
    if not isinstance(attach, bool):
        return None
    amount_raw = raw.get("amount")
    if amount_raw is None:
        amount = None
    else:
        amount = _decimal_text(amount_raw)
        if amount is None:
            logger.warning("plan price row skipped (%s %s): bad amount", provider, subscription)
            return None
    display = _display(amount_raw if amount is not None else None, currency, period, raw.get("display"))
    multiple = _text(raw.get("usage_multiple"))
    if attach and display is None and multiple is None:
        return None
    return {
        "provider": provider,
        "subscription_type": subscription,
        "rate_limit_tier": _text(raw.get("rate_limit_tier")) or "",
        "attach": attach,
        "usage_multiple": multiple,
        "compared_to": _text(raw.get("compared_to")),
        "multiple_scope": _text(raw.get("multiple_scope")),
        "amount": amount,
        "currency": currency,
        "period": period,
        "display": display,
        "note": _text(raw.get("note")),
        "source": source,
        "verified_at": verified_at,
    }


def load_rows(path: Optional[Path] = None) -> list:
    """Accepted rows from the price file. A missing or broken file is ``[]``.

    >>> isinstance(load_rows(), list) and len(load_rows()) > 0
    True
    """
    file = Path(path) if path is not None else DATA_FILE
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError):
        logger.warning("plan price file unreadable: %s", file.name)
        return []
    if not isinstance(data, dict) or data.get("version") != 1:
        logger.warning("plan price file version is not 1: %s", file.name)
        return []
    raw_rows = data.get("rows")
    if not isinstance(raw_rows, list):
        return []
    accepted = []
    for raw in raw_rows:
        row = _accept(raw)
        if row is not None:
            accepted.append(row)
    return accepted


def _public(row: dict) -> dict:
    return {key: row[key] for key in _PUBLIC}


def match_price(account: Mapping, rows: list) -> Optional[dict]:
    """The one published offer that attaches to this account, or None.

    Exact provider, subscription type and rate-limit tier wins. An account
    that has a tier does not fall back to a parent price. An account with no
    tier matches only a row whose tier is empty, and only when exactly one
    such row attaches. ``attach`` false is catalog-only. A bad row is skipped
    and the rest still match.

    >>> good = {"provider": "claude", "subscription_type": "pro", "amount": "20",
    ...         "currency": "USD", "period": "month",
    ...         "source": "https://claude.com/pricing", "verified_at": "2026-12-19"}
    >>> bad = {"provider": "claude", "subscription_type": "max", "amount": "nope",
    ...        "rate_limit_tier": "default_claude_max_5x",
    ...        "source": "https://claude.com/pricing", "verified_at": "2026-12-19"}
    >>> match_price({"subscription_type": "pro"}, [bad, good])["display"]
    '$20/mo'
    >>> match_price({"subscription_type": "max",
    ...              "rate_limit_tier": "default_claude_max_5x"}, [bad, good]) is None
    True
    """
    from jacked.usage_plans.catalog_file import provider_key

    if not isinstance(account, Mapping):
        return None
    provider = provider_key(account.get("provider"))
    subscription = (_text(account.get("subscription_type")) or "").lower()
    if not subscription:
        return None
    tier = _text(account.get("rate_limit_tier")) or ""
    hits = []
    for raw in rows:
        row = _accept(raw)
        if row is None or not row.get("attach"):
            continue
        if row.get("provider") != provider or row.get("subscription_type") != subscription:
            continue
        row_tier = row.get("rate_limit_tier") or ""
        if tier:
            if row_tier == tier:
                hits.append(row)
        elif not row_tier:
            hits.append(row)
    if len(hits) != 1:
        return None
    return _public(hits[0])


def price_for(account: Mapping) -> Optional[dict]:
    """The bundled offer for one account. Never raises.

    >>> price_for({"provider": "claude", "subscription_type": "max",
    ...            "rate_limit_tier": "default_claude_max_20x"})["display"]
    '$200/mo'
    >>> price_for({"provider": "claude", "subscription_type": "max",
    ...            "rate_limit_tier": "default_claude_max_20x"})["usage_multiple"]
    '10x'
    >>> price_for({"provider": "claude", "subscription_type": "max",
    ...            "rate_limit_tier": "default_claude_max_20x"})["multiple_scope"]
    'weekly'
    >>> price_for({"provider": "claude", "subscription_type": "max",
    ...            "rate_limit_tier": "default_claude_max_5x"})["usage_multiple"]
    '5x'
    >>> price_for({"provider": "claude", "subscription_type": "max"}) is None
    True
    >>> price_for({"provider": "codex", "subscription_type": "plus"})["display"]
    '$20/mo'
    >>> price_for({"provider": "codex", "subscription_type": "pro"})["display"]
    'from $100/mo'
    >>> price_for({"provider": "grok", "subscription_type": "super"})["usage_multiple"]
    '15x'
    >>> price_for({"provider": "claude", "subscription_type": "team"}) is None
    True
    >>> price_for({"provider": "antigravity", "subscription_type": "ultra"})["display"]
    'from $99.99/mo'
    >>> price_for({"provider": "antigravity", "subscription_type": "pro"})["display"]
    '$19.99/mo'
    """
    try:
        return match_price(account, load_rows())
    except Exception:  # noqa: BLE001 - a price bug must not drop the windows
        logger.warning("plan price lookup failed")
        return None
