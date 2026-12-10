"""Isolated-home Google OAuth sign-in flow for Antigravity."""

from __future__ import annotations

import logging
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from jacked.antigravity.accounts import (
    AntigravityAuthError,
    _switch_lock,
    build_isolated_env,
    find_matching_slot,
    probe_agy_login_status,
    upsert_antigravity_slot,
)
from jacked.antigravity.credentials import extract_token_fields, slots_dir
from jacked.antigravity.store import read_live_token_raw, write_live_token_raw
from jacked.findbin import build_cli_env, cli_exec_argv, find_bin
from jacked.providers import ANTIGRAVITY, provider_of
from jacked.public_errors import describe
from jacked.winproc import NO_WINDOW

logger = logging.getLogger("jacked.antigravity.login_import")

_OAUTH_URL_RE = re.compile(r"(https://accounts\.google\.com/[^\s<>\"']+)")
_DEFAULT_TIMEOUT = 180.0
DASHBOARD = ".sign-in"
_ABANDONED_SECONDS = 24 * 3600

_OUTCOME_MESSAGES = {
    "failed": "The Antigravity sign-in did not finish. jacked did not change any account.",
    "timed_out": "The Antigravity sign-in timed out before finishing. Start the sign-in again.",
    "no_browser": (
        "jacked could not open a browser for the Antigravity sign-in. "
        "Run `agy login` on the host computer, then add Antigravity again."
    ),
}
_STORE_FAILED = (
    "jacked could not store the Antigravity sign-in. Check the jacked log and retry."
)


def new_login_name(kind: str = DASHBOARD) -> str:
    """Return a unique directory name for an isolated Antigravity sign-in."""
    return f"{kind}-{secrets.token_hex(8)}"


def login_dir(root: Path | None = None, name: str = DASHBOARD) -> Path:
    """Return the isolated ``HOME`` directory for one in-progress sign-in."""
    return slots_dir(root) / name


def discard_login_dir(root: Path | None = None, name: str = DASHBOARD) -> None:
    """Remove the isolated sign-in home directory if present."""
    target = login_dir(root, name)
    if target.is_symlink():
        target.unlink()
        return
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)


def _discard_abandoned(root: Path | None, keep: str) -> None:
    parent = slots_dir(root)
    if not parent.is_dir():
        return
    cutoff = time.time() - _ABANDONED_SECONDS
    for entry in parent.iterdir():
        if not entry.name.startswith(DASHBOARD) or entry.name == keep:
            continue
        try:
            if entry.lstat().st_mtime < cutoff:
                discard_login_dir(root, entry.name)
        except OSError:
            continue


def prepare_login_env(
    root: Path | None = None,
    name: str = DASHBOARD,
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Create an isolated ``HOME`` with file-forced token storage for ``agy login``."""
    target = login_dir(root, name)
    discard_login_dir(root, name)
    _discard_abandoned(root, name)
    target.mkdir(parents=True, exist_ok=False)
    for d in (target.parent, target):
        try:
            d.chmod(0o700)
        except OSError:
            pass
    return build_isolated_env(target), ()


def _store_completed_login(
    db,
    login_home: Path,
    *,
    root: Path | None = None,
    reauth_account_id: int | None = None,
) -> dict[str, Any]:
    env = build_isolated_env(login_home)
    raw = read_live_token_raw(home=login_home, env=env)
    if not raw:
        raise AntigravityAuthError("Antigravity login wrote no OAuth credential. Try again.")
    try:
        fields = extract_token_fields(raw)
    except ValueError as exc:
        raise AntigravityAuthError(
            "Antigravity login returned an unreadable OAuth credential."
        ) from exc

    email = fields.get("email") or probe_agy_login_status(home=login_home, env=env)
    if not email:
        raise AntigravityAuthError(
            "Signed in to Google, but could not determine account email from `agy login --status`."
        )

    if reauth_account_id is not None:
        target = db.get_account(reauth_account_id)
        if not target or provider_of(target) != ANTIGRAVITY:
            raise AntigravityAuthError("This Antigravity account is no longer in jacked.")
        if target.get("email") and target["email"].strip().lower() != email.strip().lower():
            raise AntigravityAuthError(
                f"Signed in as {email}, expected {target['email']} for re-auth."
            )

    with _switch_lock(root):
        live_before = read_live_token_raw()
        active_before = db.get_active_account_id(provider=ANTIGRAVITY)
        matched_existing = find_matching_slot(db, email, raw, root=root)
        should_update_live = (
            not live_before
            or active_before is None
            or (matched_existing is not None and int(matched_existing["id"]) == int(active_before))
            or (reauth_account_id is not None and active_before == int(reauth_account_id))
        )
        acct, is_new = upsert_antigravity_slot(
            db,
            email=email,
            raw_json=raw,
            root=root,
            make_active=should_update_live,
        )
        if should_update_live:
            write_live_token_raw(raw)

    return {"account": acct, "is_new": is_new, "email": email, "made_active": should_update_live}


def finish_login(
    db,
    outcome: str,
    *,
    target_id: int | None = None,
    root: Path | None = None,
    name: str = DASHBOARD,
) -> dict[str, Any]:
    """Complete a background ``external_login`` run for Antigravity and return WS payload."""
    payload: dict[str, Any] = {"provider": ANTIGRAVITY, "ok": False, "account_id": target_id}
    try:
        if outcome != "signed_in":
            msg = _OUTCOME_MESSAGES.get(outcome, _OUTCOME_MESSAGES["failed"])
            payload["message"] = msg
            payload["error"] = msg
            return payload
        try:
            stored = _store_completed_login(
                db, login_dir(root, name), root=root, reauth_account_id=target_id
            )
        except AntigravityAuthError as exc:
            payload["message"] = exc.public_message
            payload["error"] = exc.public_message
            return payload
        except Exception as exc:
            logger.warning("Storing Antigravity sign-in failed: %s", describe(exc))
            payload["message"] = _STORE_FAILED
            payload["error"] = _STORE_FAILED
            return payload

        acct = stored["account"]
        email = stored["email"]
        if target_id is None:
            from jacked.web.pending_profile import adopt_pending_profile

            adopt_pending_profile(ANTIGRAVITY, email)
        payload.update(
            ok=True,
            account_id=acct.get("id"),
            email=email,
            created=stored["is_new"],
            live=stored["made_active"],
            error=None,
        )
        if stored["made_active"]:
            payload["message"] = (
                f"Signed in to Antigravity as {email}. It is the active Antigravity account."
            )
        else:
            payload["message"] = (
                f"Signed in to Antigravity as {email}. Active account did not change; "
                "select Use on this card to switch to it."
            )
        return payload
    finally:
        discard_login_dir(root, name)


def _drain_stream(stream, lines: list[str] | None, on_url: Callable[[str], None] | None) -> None:
    try:
        for raw_line in iter(stream.readline, ""):
            line = raw_line.strip()
            if not line:
                continue
            if lines is not None:
                lines.append(line)
            if on_url:
                match = _OAUTH_URL_RE.search(line)
                if match:
                    on_url(match.group(1))
    except OSError:
        pass


def run_antigravity_login(
    db,
    *,
    root: Path | None = None,
    reauth_account_id: int | None = None,
    on_url: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Run ``agy login`` blocking in a temporary HOME and import the credential."""
    agy_bin = find_bin("agy")
    if not agy_bin:
        raise AntigravityAuthError("Antigravity CLI (`agy`) was not found on PATH.")

    tmp_dir = Path(tempfile.mkdtemp(prefix="jacked-agy-login-"))
    proc: subprocess.Popen[str] | None = None
    seen_url: list[str] = []

    def _handle_url(url: str) -> None:
        if url not in seen_url:
            seen_url.append(url)
            if on_url:
                on_url(url)

    t_out: threading.Thread | None = None
    t_err: threading.Thread | None = None
    try:
        env = build_cli_env(agy_bin, build_isolated_env(tmp_dir))
        proc = subprocess.Popen(
            cli_exec_argv(agy_bin, "login"),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            creationflags=NO_WINDOW,
        )
        t_out = threading.Thread(target=_drain_stream, args=(proc.stdout, None, _handle_url), daemon=True)
        t_err = threading.Thread(target=_drain_stream, args=(proc.stderr, None, _handle_url), daemon=True)
        t_out.start()
        t_err.start()

        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            if stop_event is not None and stop_event.is_set():
                proc.terminate()
                raise AntigravityAuthError("Antigravity login cancelled.")
            if time.monotonic() >= deadline:
                proc.terminate()
                raise AntigravityAuthError("Timed out waiting for Google sign-in in browser.")
            time.sleep(0.15)

        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

        if proc.returncode != 0:
            raise AntigravityAuthError(
                f"Antigravity login failed (exit code {proc.returncode}). Check browser sign-in and retry."
            )

        stored = _store_completed_login(
            db, tmp_dir, root=root, reauth_account_id=reauth_account_id
        )
        stored["verification_uri"] = seen_url[0] if seen_url else None
        return stored
    finally:
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except (OSError, subprocess.SubprocessError):
                    pass
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        for t in (t_out, t_err):
            if t is not None and t.is_alive():
                t.join(timeout=2.0)
        shutil.rmtree(tmp_dir, ignore_errors=True)
