"""Refusal rules for the Codex account swap (``switching.swap_codex_account``).

Each rule only reads. The swap runs every rule before its first write, so a
refused swap leaves ``config.toml`` and every ``auth.json`` unchanged. A
refusal raises ``CodexSwapError``: ``str(exc)`` is the message for the user,
and ``exc.reason`` is a short code for the log.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Optional

from jacked.public_errors import PublicError

from .credentials import detect_codex_account, extract_identity
from .usage_rpc import REVOKED


class CodexSwapError(PublicError):
    """A Codex account swap was refused or failed (guardrail tripped).

    ``str(exc)`` is the message for the user. ``reason`` is a short code for
    the log, and it is values-free: never a token, an email or a timestamp.

    >>> exc = CodexSwapError("stored Codex auth.json has no credential", reason="slot_no_credential")
    >>> str(exc), exc.reason
    ('stored Codex auth.json has no credential', 'slot_no_credential')
    """

    def __init__(self, message: str, *, reason: str = "refused") -> None:
        super().__init__(message)
        self.reason = reason


_KEYRING_REFUSAL = (
    "Codex keeps its credentials in the OS keyring; jacked can switch only "
    'file-stored credentials. Set cli_auth_credentials_store = "file" in '
    "config.toml and sign in again."
)
_AUTO_REFUSAL = (
    'Codex has no file-stored credentials to switch (store mode "auto" with no '
    'usable auth.json). Set cli_auth_credentials_store = "file" in config.toml '
    "and sign in again."
)
UNREADABLE_ROOT_REFUSAL = (
    "Codex auth.json is not readable, so jacked cannot save its tokens before "
    "the switch. Wait a moment and try again. If the problem continues, run "
    "`codex login`."
)
_OLDER_REFUSAL = (
    "refusing to replay a stale Codex snapshot: the live credential "
    "for this account is newer; replaying the old one would invalidate "
    "the rotated refresh token (run `codex login` to re-capture)"
)
_NOT_NEWER_REFUSAL = (
    "refusing to replay a Codex snapshot that is not provably newer than the "
    "live credential for this account. Its refresh token is different, and "
    "the replay can replace the live token with one that no longer works. "
    "Run `codex login` to capture the account again."
)


def refuse_unswitchable_store(base: Path, env: Optional[Mapping[str, str]]) -> None:
    """Refuse a swap when Codex can keep the live credential outside auth.json.

    jacked switches an account by replacing ``auth.json``. Under "keyring", and
    under "auto" with no credential in ``auth.json``, the live credential can
    be in the OS keyring. To force "file" storage then changes the store that
    the user chose, so the swap stops before it writes anything.
    """
    status = detect_codex_account(base, env)
    if status.store_mode == "keyring":
        raise CodexSwapError(_KEYRING_REFUSAL, reason="store_mode=keyring")
    if status.store_mode == "auto" and not status.present:
        raise CodexSwapError(
            _AUTO_REFUSAL, reason="store_mode=auto auth_json=no_credential"
        )


def validate_field_complete(data: Optional[dict]) -> None:
    """A slot we're about to make active must be a complete auth.json.

    Writing one missing ``auth_mode`` (or with no credential) breaks Codex and
    browser-use auth (cockpit-tools#666).
    """
    if not data:
        raise CodexSwapError(
            "stored Codex credentials are missing or unreadable",
            reason="slot_unreadable",
        )
    if not data.get("auth_mode"):
        raise CodexSwapError(
            "stored Codex auth.json is missing 'auth_mode' (would break Codex)",
            reason="slot_no_auth_mode",
        )
    if not (data.get("tokens") or data.get("OPENAI_API_KEY")):
        raise CodexSwapError(
            "stored Codex auth.json has no credential", reason="slot_no_credential"
        )


def refuse_revoked_slot(db, account_id: int, slot: Mapping) -> None:
    """Refuse to make a login live that Codex already revoked, unless a new
    sign-in replaced it after the rejection.

    Only a sign-in or a renewal moves ``last_refresh``. The time of the file
    proves nothing: each switch away writes the live login into its slot again.
    """
    row = db.get_account(account_id) or {}
    if row.get("last_error") != REVOKED:
        return
    rejected, refreshed = parse_refresh(row.get("last_error_at")), parse_refresh(slot.get("last_refresh"))
    if rejected is None or refreshed is None or refreshed <= rejected:
        raise CodexSwapError(
            "Codex revoked the saved login for this account. In the jacked dashboard, "
            "choose Re-auth for it, then switch.",
            reason="slot_revoked",
        )


def signed_out_account_id(db, live_id: Optional[int]) -> Optional[int]:
    """The account whose saved login Codex probably killed, or None.

    A sign-out in Codex revokes the refresh token at OpenAI, and the saved copy
    in the slot holds that same token. ``codex login`` signs out first, so a
    sign-in to a different account does it too. In both cases the account that
    was active last does not own the live login (``live_id``) any more.
    """
    last = db.get_active_account_id(provider="codex")
    return last if last != live_id else None


def parse_refresh(ts: Optional[str]) -> Optional[datetime]:
    """Parse ``last_refresh``. A time with no zone is UTC. None when unusable.

    >>> parse_refresh("2026-06-28T12:00:00.651297123Z").isoformat()
    '2026-06-28T12:00:00.651297+00:00'
    >>> parse_refresh("2026-06-28T12:00:00") == parse_refresh("2026-06-28T12:00:00Z")
    True
    >>> parse_refresh("not a time") is None, parse_refresh(None) is None
    (True, True)
    """
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    # Codex writes UTC. A naive time must compare, not raise a TypeError.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def slot_copy_allowed(slot: Optional[Mapping], live: Mapping) -> bool:
    """True when the timer copy can put ``live`` over ``slot``.

    ``jacked codex launch`` runs Codex with ``CODEX_HOME`` set to the slot,
    so Codex can rotate the slot while the root keeps the spent token of the
    same account. The copy runs only when the slot has no refresh token, or
    when the live ``last_refresh`` is strictly newer.

    >>> slot = {"tokens": {"refresh_token": "s"}, "last_refresh": "2026-07-02T00:00:00Z"}
    >>> slot_copy_allowed(slot, {"last_refresh": "2026-07-01T00:00:00Z"})
    False
    >>> slot_copy_allowed(slot, {"last_refresh": "2026-07-03T00:00:00Z"})
    True
    >>> slot_copy_allowed({}, {}), slot_copy_allowed(slot, {})
    (True, False)
    """
    if not slot or not _refresh_token(slot):
        return True
    live_ref = parse_refresh(live.get("last_refresh"))
    slot_ref = parse_refresh(slot.get("last_refresh"))
    return live_ref is not None and slot_ref is not None and live_ref > slot_ref


def slot_is_newer(slot: Optional[Mapping], live: Mapping) -> bool:
    """True when ``slot`` holds a strictly newer ``last_refresh`` than ``live``.

    The swap does not capture the live root over such a slot: the root holds
    a token that Codex already spent in that slot.

    >>> slot_is_newer({"last_refresh": "2026-07-02T00:00:00Z"},
    ...               {"last_refresh": "2026-07-01T00:00:00Z"})
    True
    >>> slot_is_newer(None, {}), slot_is_newer({}, {"last_refresh": "2026-07-01T00:00:00Z"})
    (False, False)
    """
    if not slot:
        return False
    slot_ref = parse_refresh(slot.get("last_refresh"))
    live_ref = parse_refresh(live.get("last_refresh"))
    return slot_ref is not None and live_ref is not None and slot_ref > live_ref


def verify_slot_owner(db, target_id: int, login: Mapping, live: Optional[Mapping]) -> None:
    """An isolated Codex sign-in can replace the login in a registered slot."""
    from .accounts import exact_codex_account_id

    if not live and db.get_account(target_id) is None:
        return  # Restoring a standalone slot into a signed-out home.
    if login.get("tokens") and exact_codex_account_id(db, extract_identity(login)) != target_id:
        raise CodexSwapError(
            "The saved Codex login does not match this account. Sign in again and add it to Accounts.",
            reason="slot_owner_mismatch",
        )


def same_codex_identity(a, b) -> bool:
    """A workspace may have several seats. Require proof before separating them."""
    ia, ib = extract_identity(a), extract_identity(b)
    if ia.account_id and ib.account_id:
        if ia.account_id != ib.account_id:
            return False
        # An email change alone cannot rule out a replay. Only distinguish
        # two registered seats when both member IDs and emails differ.
        fields = (ia.user_id, ib.user_id, ia.email, ib.email)
        if not all(isinstance(value, str) and value.strip() for value in fields):
            return True
        return (
            ia.user_id.strip() == ib.user_id.strip()
            or ia.email.strip().casefold() == ib.email.strip().casefold()
        )
    if ia.email and ib.email:
        return ia.email.lower() == ib.email.lower()
    return False


def _refresh_token(auth: Mapping) -> Optional[str]:
    tokens = auth.get("tokens")
    return tokens.get("refresh_token") if isinstance(tokens, dict) else None


def _unproven_age(target: Optional[datetime], live: Optional[datetime]) -> str:
    """Values-free word for two refresh times that prove no order.

    >>> _unproven_age(None, None), _unproven_age(None, 1), _unproven_age(1, None)
    ('both_missing', 'target_missing', 'live_missing')
    >>> _unproven_age(1, 1)
    'equal'
    """
    if target is None:
        return "both_missing" if live is None else "target_missing"
    return "live_missing" if live is None else "equal"


def refuse_stale_replay(target: dict, live: Optional[dict]) -> None:
    """Refuse writing ``target`` over ``live`` when that can lose the rotated
    refresh token of the SAME account (Codex rejects a used one).

    Match workspace and seat when available, else email. This also protects
    personal accounts (account_id == ""). API-key creds
    (no email/id_token, no token rotation) have no stale-replay hazard.

    A strictly older snapshot is refused. A snapshot with a different refresh
    token is refused too, unless its ``last_refresh`` is strictly newer: an
    equal, a missing or an unusable time does not prove which token Codex
    rotated last. The same refresh token at an equal or a newer time is not a
    replay, because the live token stays valid."""
    if not live or not same_codex_identity(target, live):
        return  # nothing live, or a different account: a normal switch
    t_ref = parse_refresh(target.get("last_refresh"))
    l_ref = parse_refresh(live.get("last_refresh"))
    if t_ref is not None and l_ref is not None and t_ref < l_ref:
        raise CodexSwapError(_OLDER_REFUSAL, reason="snapshot_older")
    if _refresh_token(target) == _refresh_token(live):
        return
    if t_ref is None or l_ref is None or t_ref == l_ref:
        raise CodexSwapError(
            _NOT_NEWER_REFUSAL,
            reason="snapshot_not_provably_newer last_refresh="
            + _unproven_age(t_ref, l_ref),
        )
