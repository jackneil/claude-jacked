"""Sign in to OpenAI Codex in an isolated home, then store that login for one account.

``codex login --device-auth`` writes ``$CODEX_HOME/auth.json`` when
``cli_auth_credentials_store = "file"``. Running it inside
``$CODEX_HOME/accounts/.sign-in-<token>`` lets jacked add secondary Codex
accounts or re-authenticate an existing account without replacing the active
live ``~/.codex/auth.json`` credential, and avoids placing ``CODEX_HOME`` under
the OS temp directory.
"""

from __future__ import annotations

import logging
import secrets
import shutil
import time
from pathlib import Path
from typing import Mapping, Optional

from jacked.codex.accounts import CODEX_EXPIRES_SENTINEL, CodexImportError
from jacked.codex.credentials import (
    CodexCredentialStatus,
    CodexIdentity,
    codex_home,
    detect_codex_account,
    ensure_file_storage,
    extract_identity,
    read_auth_json,
)
from jacked.codex.row_match import EXACT, codex_row_match
from jacked.codex.switching import (
    _atomic_write_json,
    _codex_swap_lock,
    codex_account_home,
    codex_slot_auth_path,
    find_codex_account_id,
)
from jacked.providers import CODEX, provider_of

logger = logging.getLogger(__name__)

DASHBOARD = ".sign-in"
CLI = ".sign-in-cli"
_ABANDONED_SECONDS = 24 * 3600

_OUTCOME_MESSAGES = {
    "failed": "The Codex sign-in did not finish. jacked did not change any account.",
    "timed_out": (
        "The Codex sign-in code expired before the sign-in was done. "
        "Start the sign-in again."
    ),
    "no_browser": (
        "jacked could not open a browser for the Codex sign-in. Run `codex login` "
        "on the computer that runs jacked, then add the Codex account again."
    ),
}
_STORE_FAILED = (
    "jacked could not store the Codex sign-in. Check the jacked log, then try "
    "the sign-in again."
)


def new_login_name(kind: str = DASHBOARD) -> str:
    """Return a unique name for one isolated Codex sign-in directory.

    >>> new_login_name().startswith(".sign-in-"), new_login_name(CLI).startswith(".sign-in-cli-")
    (True, True)
    >>> new_login_name() != new_login_name()
    True
    """
    return f"{kind}-{secrets.token_hex(8)}"


def login_dir(home: Optional[Path] = None, name: str = DASHBOARD) -> Path:
    """Return the isolated ``CODEX_HOME`` path under ``accounts/`` (not Temp).

    >>> login_dir(Path("/h/.codex")).as_posix()
    '/h/.codex/accounts/.sign-in'
    """
    root = home if home is not None else codex_home()
    return root / "accounts" / name


def discard_login_dir(home: Optional[Path] = None, name: str = DASHBOARD) -> None:
    """Remove the isolated sign-in home directory if it exists."""
    target = login_dir(home, name)
    if target.is_symlink():
        target.unlink()
        return
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)


def _discard_abandoned(root: Path, keep: str) -> None:
    parent = root / "accounts"
    if not parent.is_dir():
        return
    cutoff = time.time() - _ABANDONED_SECONDS
    try:
        entries = list(parent.iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.name.startswith(DASHBOARD) or entry.name == keep:
            continue
        try:
            if entry.lstat().st_mtime < cutoff:
                discard_login_dir(root, entry.name)
        except OSError:
            continue


def prepare_login_env(
    home: Optional[Path] = None, name: str = DASHBOARD
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Create an isolated ``CODEX_HOME`` forced to ``file`` credential storage."""
    root = home if home is not None else codex_home()
    target = login_dir(root, name)
    discard_login_dir(root, name)
    _discard_abandoned(root, name)
    target.mkdir(parents=True, exist_ok=False)
    for directory in (target.parent, target):
        try:
            directory.chmod(0o700)
        except OSError:
            pass
    source_cfg = root / "config.toml"
    if source_cfg.is_file() and not source_cfg.is_symlink():
        try:
            shutil.copyfile(source_cfg, target / "config.toml")
        except OSError:
            logger.debug("Could not copy Codex config.toml into the sign-in home")
    ensure_file_storage(target)
    return {"CODEX_HOME": str(target)}, ()


def live_codex_login_owner(
    db,
    home: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> tuple[bool, Optional[int], CodexCredentialStatus]:
    """Check whether the live Codex login is swappable and already tracked."""
    root = home if home is not None else codex_home(env)
    status = detect_codex_account(root, env)
    if status.swappable and status.identity and status.identity.email:
        return True, find_codex_account_id(db, status.identity), status
    return False, None, status


def _same_codex_identity(account: dict, ident: CodexIdentity) -> bool:
    """Return True when ``ident`` belongs to ``account``."""
    stored_org = (account.get("organization_uuid") or "").strip()
    login_org = (ident.account_id or "").strip()
    if stored_org and login_org and stored_org != login_org:
        return False
    stored_email = (account.get("email") or "").strip().lower()
    login_email = (ident.email or "").strip().lower()
    return bool(stored_email) and stored_email == login_email


def _read_signed_in_login(sign_in_home: Path) -> tuple[dict, CodexIdentity]:
    """The auth.json the sign-in wrote and its identity, or CodexImportError."""
    data = read_auth_json(sign_in_home) or {}
    tokens = data.get("tokens") or {}
    if not (tokens.get("access_token") or data.get("OPENAI_API_KEY")):
        raise CodexImportError(
            "The Codex sign-in wrote no usable login. Try the sign-in again."
        )
    ident = extract_identity(data)
    if not ident.email:
        raise CodexImportError(
            "Signed in to Codex, but no email was found in the login token."
        )
    return data, ident


def _resolve_account_id(db, target_id: Optional[int], ident: CodexIdentity) -> Optional[int]:
    """The row this sign-in writes, or None for a new row.

    A re-auth writes its target, and only when the login is that account. An
    Add writes the row with the same email AND workspace, the key the
    accounts table enforces: a second seat of the same workspace, or the same
    email in another workspace, is a new account, never an overwrite.
    """
    if target_id is not None:
        target = db.get_account(target_id)
        if not target or provider_of(target) != CODEX:
            raise CodexImportError("This Codex account is not in jacked any more.")
        if not _same_codex_identity(target, ident):
            raise CodexImportError(
                f"You signed in as {ident.email}, not as {target.get('email')}. "
                "jacked did not change the account. Re-auth again and sign in as "
                f"{target.get('email')}."
            )
        return target_id
    for row in db.list_accounts(include_inactive=True):
        if provider_of(row) == CODEX and codex_row_match(
            row.get("email"), row.get("organization_uuid"), ident.email, ident.account_id
        ) == EXACT:
            return row["id"]
    return None


def _upsert_row(db, account_id: Optional[int], ident: CodexIdentity) -> tuple[int, bool]:
    """(account id, created) after writing the login's plan and workspace."""
    if account_id is not None:
        db.update_account(
            account_id, subscription_type=ident.plan, organization_uuid=ident.account_id
        )
        return account_id, False
    row = db.create_account(
        email=ident.email,
        access_token="codex-managed",
        expires_at=CODEX_EXPIRES_SENTINEL,
        refresh_token=None,
        subscription_type=ident.plan,
        organization_uuid=ident.account_id,
        provider=CODEX,
    )
    return row["id"], True


def _live_owner(db, status: CodexCredentialStatus) -> Optional[int]:
    """The account the live login belongs to, or None (unknown or unreadable)."""
    ident = status.identity
    if status.swappable and ident is not None and ident.email:
        return find_codex_account_id(db, ident)
    return None


def _may_write_live(
    root: Path, status: CodexCredentialStatus, owner: Optional[int], account_id: int
) -> bool:
    """Whether this sign-in may replace the live ``~/.codex/auth.json``.

    Only into a file store, and only over nothing or over this same account.
    A live auth.json that does not parse is somebody's login mid-write, not
    an empty slot, and "auto" with no auth.json keeps its login in the OS
    keyring: neither is overwritten, and the user's config.toml stays as is.
    """
    if status.store_mode == "keyring":
        return False
    if (root / "auth.json").exists():
        return status.present and owner == account_id
    return status.store_mode == "file"


def store_signed_in_login(
    db,
    *,
    target_id: Optional[int] = None,
    home: Optional[Path] = None,
    name: str = DASHBOARD,
) -> dict:
    """Store the signed-in Codex auth.json from the isolated login home.

    Writes the account's slot under ``$CODEX_HOME/accounts/<id>/auth.json``,
    and the shared live ``auth.json`` only when :func:`_may_write_live` says so.
    """
    root = home if home is not None else codex_home()
    data, ident = _read_signed_in_login(login_dir(root, name))
    account_id = _resolve_account_id(db, target_id, ident)
    with _codex_swap_lock(root) as acquired:
        if not acquired:
            raise CodexImportError(
                "Codex switch lock is busy. Wait a moment and try again."
            )
        root_status = detect_codex_account(root)
        live_owner = _live_owner(db, root_status)
        account_id, created = _upsert_row(db, account_id, ident)
        try:
            _atomic_write_json(codex_slot_auth_path(account_id, root), data)
            ensure_file_storage(codex_account_home(account_id, root))
        except OSError:
            if created:  # no card with no login behind it, no login with no card
                db.delete_account(account_id)
                shutil.rmtree(codex_account_home(account_id, root), ignore_errors=True)
            raise
        make_live = _may_write_live(root, root_status, live_owner, account_id)
        if make_live:
            ensure_file_storage(root)
            _atomic_write_json(root / "auth.json", data)

    enable = {"is_active": 1} if target_id is None else {}
    db.update_account(account_id, validation_status="valid", **enable)
    if make_live:
        db.set_active_account_id(account_id, provider=CODEX)
    account = db.get_account(account_id) or {"id": account_id, "email": ident.email}
    logger.info(
        "Stored Codex sign-in for account %s (created=%s, live=%s)",
        account_id, created, make_live,
    )
    unswitchable = root_status.store_mode == "keyring" or (
        root_status.store_mode == "auto" and not (root / "auth.json").exists()
    )
    return {"account": account, "created": created, "live": make_live, "store_unswitchable": unswitchable}


def _cleanup_pending_profile(email: str) -> None:
    """Adopt the pending Codex browser profile under ``email``.

    A profile the browser still holds stays pending (adopt's own contract):
    deleting it here would tear a live profile out from under the browser.
    """
    from jacked.web.pending_profile import adopt_pending_profile

    adopt_pending_profile(CODEX, email)


def finish_login(
    db,
    outcome: str,
    *,
    target_id: Optional[int] = None,
    home: Optional[Path] = None,
    name: str = DASHBOARD,
) -> dict:
    """Complete a background Codex sign-in and return the WebSocket payload."""
    payload: dict = {"provider": CODEX, "ok": False, "account_id": target_id}
    try:
        if outcome != "signed_in":
            payload["message"] = _OUTCOME_MESSAGES.get(outcome, _OUTCOME_MESSAGES["failed"])
            return payload
        try:
            stored = store_signed_in_login(db, target_id=target_id, home=home, name=name)
        except CodexImportError as exc:
            payload["message"] = exc.public_message
            return payload
        except Exception as exc:  # noqa: BLE001 - dashboard must always get a result
            logger.warning("Storing Codex sign-in failed: %s", type(exc).__name__)
            payload["message"] = _STORE_FAILED
            return payload

        account = stored["account"]
        email = account.get("email") or ""
        if target_id is None and email:
            _cleanup_pending_profile(email)
        payload.update(
            ok=True,
            account_id=account.get("id"),
            email=email,
            created=stored["created"],
            live=stored["live"],
            error=None,
            message=_stored_message(stored, email),
        )
        return payload
    finally:
        discard_login_dir(home, name)


def _stored_message(stored: dict, email: str) -> str:
    if stored["live"]:
        return f"Signed in to Codex as {email}. It is the active Codex account."
    if stored["store_unswitchable"]:
        return (
            f"Saved Codex account {email}. Set cli_auth_credentials_store = \"file\" "
            "in ~/.codex/config.toml to switch the active Codex login from jacked."
        )
    return (
        f"Saved Codex account {email}. Your active Codex login stayed untouched; "
        "select Use on this card to switch to it."
    )
