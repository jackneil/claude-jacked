"""The facts about an account that ``GET /api/auth/accounts`` answers with.

``jacked.api.routes.auth`` builds these from an account row and puts them in
``AccountResponse``. The WebSocket pushes that carry a full account use the
same models.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class UsageBlock(BaseModel):
    """The provider's own verdict that the account may not send requests.

    reason is ``limit_reached``, ``spend_limit`` or ``blocked``; resets_at
    is when the provider says the block lifts (None when it did not say).
    """

    reason: str
    resets_at: Optional[str] = None
    # usage_cached_at of the reading that carried the verdict (epoch seconds).
    read_at: Optional[int] = None


class ResetCredits(BaseModel):
    """The usage resets a Codex account can still spend.

    ``available`` is the provider's own count, less each listed credit whose
    expiry is after the usage read and not after now (none when the time of
    the read is unknown). ``next_expires_at`` is the soonest expiry
    still to come (ISO), or None when no credit has one. An account with no
    reading has no object at all, never a count of 0
    (:mod:`jacked.codex.reset_credits`).
    """

    available: int
    next_expires_at: Optional[str] = None


class PlanInfo(BaseModel):
    """The account's plan, from the plan catalog (:mod:`jacked.usage_plans`).

    ``label`` is the provider's own plan name when the profile has one, else
    the catalog label, else the raw subscription type (``label_source``:
    ``provider``, ``catalog``, ``raw`` or ``none``). ``formerly`` is the
    previous name ("Max 20x" for Ultra). ``drift`` lists where the live
    payload contradicts the catalog. ``catalog_verified_at`` is this release.
    ``list_price`` is the published offer when the stored plan matches a row.
    """

    id: Optional[str] = None
    label: Optional[str] = None
    formerly: Optional[str] = None
    label_source: str = "none"
    drift: list[str] = Field(default_factory=list)
    catalog_verified_at: Optional[str] = None
    list_price: Optional[dict] = None


class WindowInfo(BaseModel):
    """One usage window of the account.

    ``state`` is ``present`` (the account has the window), ``absent`` (the
    account does not have it) or ``unknown`` (jacked cannot tell yet; every
    decision counts it as a window). ``temporary`` marks a window that the
    provider removes later (an Ultra account before verification).
    ``seconds`` is the length of the window. ``note`` is the text to show
    for the window state, or None.
    """

    state: str
    temporary: bool = False
    seconds: int
    note: Optional[str] = None


class AccountWindows(BaseModel):
    """The account's 5-hour and 7-day windows."""

    five_hour: WindowInfo
    seven_day: WindowInfo
