"""M6: guardrailed Codex account switching.

Covers the in-place active swap (capture the outgoing live auth.json FIRST,
write the target field-complete with no field loss, refuse a stale-snapshot
replay, set the per-provider active account, signal restart) and the
per-account CODEX_HOME slot/home + launch env.
"""

import base64
import contextlib
import json
import os

import pytest

from jacked.codex import switching as sw
from jacked.codex.switching import CodexSwapError
from jacked.web.database import Database
from tests._platform import requires_posix_file_modes


def _b64url(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def _jwt(account_id, email="dev@example.com", user_id=None):
    h = _b64url({"alg": "RS256", "typ": "JWT"})
    p = _b64url({
        "email": email,
        "exp": 9999999999,
        "https://api.openai.com/auth": {
            "chatgpt_account_id": account_id,
            "chatgpt_plan_type": "pro",
            "chatgpt_user_id": user_id,
        },
    })
    s = base64.urlsafe_b64encode(b"sig").rstrip(b"=").decode()
    return f"{h}.{p}.{s}"


def _auth(account_id, email="dev@example.com", last_refresh="2026-06-27T00:00:00Z",
          api_key=None, extra=None):
    d = {
        "OPENAI_API_KEY": api_key,
        "auth_mode": "chatgpt",
        "tokens": {
            "id_token": _jwt(account_id, email),
            "access_token": f"access-{account_id}",
            "refresh_token": f"refresh-{account_id}",
            "account_id": account_id,
        },
        "last_refresh": last_refresh,
    }
    if extra:
        d.update(extra)
    return d


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "jacked.db"))
    yield d
    d.close()


# --------------------------------------------------------------------------
# seed / slots
# --------------------------------------------------------------------------

def test_seed_codex_slot_captures_root(tmp_path):
    base = tmp_path / ".codex"
    _write(base / "auth.json", _auth("acct-live"))
    assert sw.seed_codex_slot(7, base) is True
    slot = json.loads(sw.codex_slot_auth_path(7, base).read_text())
    assert slot["tokens"]["account_id"] == "acct-live"


def test_seed_codex_slot_no_root_returns_false(tmp_path):
    base = tmp_path / ".codex"
    base.mkdir()
    assert sw.seed_codex_slot(7, base) is False


def test_swap_lock_uses_non_signalling_process_probe(tmp_path, monkeypatch):
    base = tmp_path / ".codex"
    lock_dir = base / ".jacked-codex-swap.lock"
    lock_dir.mkdir(parents=True)
    (lock_dir / "pid").write_text(str(os.getpid()))
    observed = []
    monkeypatch.setattr(sw, "process_liveness", lambda pid: observed.append(pid) or True)
    monkeypatch.setattr(sw.time, "sleep", lambda _delay: None)
    monkeypatch.setattr(
        sw.os,
        "kill",
        lambda *_args: pytest.fail("lock liveness checks must never signal a process"),
    )

    with sw._codex_swap_lock(base, retries=1) as acquired:
        assert acquired is False

    assert observed == [os.getpid()]


def test_swap_lock_preserves_owner_when_liveness_is_unknown(tmp_path, monkeypatch):
    base = tmp_path / ".codex"
    lock_dir = base / ".jacked-codex-swap.lock"
    lock_dir.mkdir(parents=True)
    (lock_dir / "pid").write_text("4242")
    monkeypatch.setattr(sw, "process_liveness", lambda _pid: None)
    monkeypatch.setattr(sw.time, "sleep", lambda _delay: None)

    with sw._codex_swap_lock(base, retries=1) as acquired:
        assert acquired is False

    assert lock_dir.exists()


# --------------------------------------------------------------------------
# swap — the guardrails
# --------------------------------------------------------------------------

def test_swap_field_complete_and_captures_outgoing(tmp_path, db):
    base = tmp_path / ".codex"
    # B is live; A is a stored slot. Both are known Codex accounts. Switch to A.
    a = db.create_account("a@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="acct-A")
    b = db.create_account("b@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="acct-B")
    b_live = _auth("acct-B", email="b@x.com", last_refresh="2026-06-28T10:00:00Z")
    a_slot = _auth("acct-A", email="a@x.com", last_refresh="2026-06-28T09:00:00Z",
                   api_key=None, extra={"custom_field": "keepme"})
    _write(base / "auth.json", b_live)
    _write(sw.codex_slot_auth_path(a["id"], base), a_slot)
    db.set_active_account_id(b["id"], provider="codex")

    result = sw.swap_codex_account(db, a["id"], base=base)

    # Root now holds A, field-complete (every key preserved, incl. the extra one).
    root = json.loads((base / "auth.json").read_text())
    assert root == a_slot
    assert root["custom_field"] == "keepme"
    assert root["auth_mode"] == "chatgpt"
    # Outgoing (B) was captured into its slot FIRST (resolved from the live file).
    b_captured = json.loads(sw.codex_slot_auth_path(b["id"], base).read_text())
    assert b_captured == b_live
    # Bookkeeping
    assert result.captured_outgoing is True
    assert result.restart_required is True
    assert result.outgoing_id == b["id"]
    assert db.get_active_account_id("codex") == a["id"]
    assert db.get_active_account_id("claude") is None  # provider-isolated


def test_swap_uses_login_rotated_while_waiting_for_usage(tmp_path, db, monkeypatch):
    base = tmp_path / ".codex"
    target = db.create_account("a@example.com", "t", 9999999999, provider="codex",
                               organization_uuid="A")
    slot = sw.codex_slot_auth_path(target["id"], base)
    login = _auth("A", email="a@example.com")
    _write(slot, login)
    (base / "config.toml").write_text('cli_auth_credentials_store = "file"\n')

    @contextlib.contextmanager
    def after_poll(root):
        login["tokens"]["refresh_token"] = "rotated-by-usage"
        _write(slot, login)
        yield True

    monkeypatch.setattr(sw, "_codex_swap_lock", after_poll)
    sw.swap_codex_account(db, target["id"], base=base)
    assert json.loads((base / "auth.json").read_text()) == login


def test_swap_refuses_stale_replay_same_account(tmp_path, db):
    base = tmp_path / ".codex"
    # Live root is account A @ T2 (newer); the slot is account A @ T1 (older).
    live = _auth("acct-A", last_refresh="2026-06-28T12:00:00Z")
    stale_slot = _auth("acct-A", last_refresh="2026-06-28T08:00:00Z")
    _write(base / "auth.json", live)
    _write(sw.codex_slot_auth_path(1, base), stale_slot)
    db.set_active_account_id(1, provider="codex")

    with pytest.raises(CodexSwapError, match="stale"):
        sw.swap_codex_account(db, 1, base=base)
    # Root is untouched (still the newer live one).
    assert json.loads((base / "auth.json").read_text())["last_refresh"] == "2026-06-28T12:00:00Z"


def test_swap_missing_slot_raises(tmp_path, db):
    base = tmp_path / ".codex"
    _write(base / "auth.json", _auth("acct-B"))
    with pytest.raises(CodexSwapError):
        sw.swap_codex_account(db, 99, base=base)


def test_swap_refuses_incomplete_slot(tmp_path, db):
    base = tmp_path / ".codex"
    _write(base / "auth.json", _auth("acct-B"))
    # Slot missing auth_mode → would break Codex.
    _write(sw.codex_slot_auth_path(1, base), {"tokens": {"id_token": _jwt("acct-A")}})
    with pytest.raises(CodexSwapError, match="auth_mode"):
        sw.swap_codex_account(db, 1, base=base)


def test_swap_different_account_not_treated_as_stale(tmp_path, db):
    base = tmp_path / ".codex"
    # Live A @ T2; target B @ T1 — older, but DIFFERENT account → allowed.
    db.create_account("b@x.com", "t", 9999999999, provider="codex", organization_uuid="acct-B")
    db.create_account("a@x.com", "t", 9999999999, provider="codex", organization_uuid="acct-A")
    _write(base / "auth.json", _auth("acct-A", email="a@x.com", last_refresh="2026-06-28T12:00:00Z"))
    _write(sw.codex_slot_auth_path(1, base),
           _auth("acct-B", email="b@x.com", last_refresh="2026-06-28T08:00:00Z"))
    db.set_active_account_id(2, provider="codex")
    result = sw.swap_codex_account(db, 1, base=base)
    assert result.ok
    assert json.loads((base / "auth.json").read_text())["tokens"]["account_id"] == "acct-B"


def test_swap_distinguishes_verified_seats_in_one_workspace(tmp_path, db):
    base = tmp_path / ".codex"
    a, b = [db.create_account(email, "t", 9999999999, provider="codex", organization_uuid="W")
            for email in ("a@x.com", "b@x.com")]
    live = _auth("W", last_refresh="2026-06-28T12:00:00Z")
    live["tokens"]["id_token"] = _jwt("W", a["email"], "member-a")
    _write(base / "auth.json", live)
    slot = sw.codex_slot_auth_path(b["id"], base)
    older = _auth("W", last_refresh="2026-06-27T12:00:00Z")
    older["tokens"]["refresh_token"] = "refresh-b"
    for member in (None, "member-a"):
        older["tokens"]["id_token"] = _jwt("W", b["email"], member)
        _write(slot, older)
        with pytest.raises(sw.CodexSwapError, match="stale"):
            sw.swap_codex_account(db, b["id"], base=base)
        assert json.loads((base / "auth.json").read_text()) == live
    older["tokens"]["id_token"] = _jwt("W", b["email"], "member-b")
    # An isolated session signed into B inside A's home. Do not replace A.
    _write(sw.codex_slot_auth_path(a["id"], base), older)
    with pytest.raises(sw.CodexSwapError, match="does not match"):
        sw.swap_codex_account(db, a["id"], base=base)
    assert json.loads((base / "auth.json").read_text()) == live
    assert not (base / "config.toml").exists()
    _write(slot, older)
    result = sw.swap_codex_account(db, b["id"], base=base)
    assert result.outgoing_id == a["id"] and result.captured_outgoing
    assert json.loads((base / "auth.json").read_text()) == older
    assert json.loads(sw.codex_slot_auth_path(a["id"], base).read_text()) == live


def test_swap_captures_to_live_root_owner_not_tracked_pointer(tmp_path, db):
    """Hardening: capture the live tokens to the slot of the live auth.json's
    TRUE owner (e.g. after an out-of-band `codex login`), not jacked's possibly
    stale tracked pointer."""
    base = tmp_path / ".codex"
    a = db.create_account("a@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="acct-A")
    z = db.create_account("z@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="acct-Z")
    _write(base / "auth.json", _auth("acct-Z", email="z@x.com"))   # live root = Z
    _write(sw.codex_slot_auth_path(a["id"], base), _auth("acct-A", email="a@x.com"))
    db.set_active_account_id(999, provider="codex")                 # stale pointer

    result = sw.swap_codex_account(db, a["id"], base=base)
    # Z's live tokens were filed to Z's slot (its true owner), not slot 999.
    z_slot = json.loads(sw.codex_slot_auth_path(z["id"], base).read_text())
    assert z_slot["tokens"]["account_id"] == "acct-Z"
    assert not sw.codex_slot_auth_path(999, base).exists()
    assert result.outgoing_id == z["id"]


def test_swap_captures_empty_org_outgoing_by_email(tmp_path, db):
    """Capture-first must still fire when the outgoing account has an empty org
    sentinel (no chatgpt_account_id) and the tracked pointer is unset — resolved
    by EMAIL, not org. (Regression for the /dcr empty-org token-loss finding.)"""
    base = tmp_path / ".codex"
    o = db.create_account("o@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="")   # outgoing, empty org
    db.create_account("a@x.com", "t", 9999999999, provider="codex",
                      organization_uuid="acct-A")
    a_id = [x["id"] for x in db.list_accounts() if x["email"] == "a@x.com"][0]
    _write(base / "auth.json", _auth("", email="o@x.com"))  # live root = O, empty org
    _write(sw.codex_slot_auth_path(a_id, base), _auth("acct-A", email="a@x.com"))
    # NOTE: no set_active_account_id — the tracked pointer is None on purpose.

    result = sw.swap_codex_account(db, a_id, base=base)
    assert result.captured_outgoing is True
    assert result.outgoing_id == o["id"]
    o_slot = json.loads(sw.codex_slot_auth_path(o["id"], base).read_text())
    assert o_slot["tokens"]["account_id"] == ""  # the empty-org account's live tokens


def test_swap_refuses_to_replace_an_unknown_live_login(tmp_path, db):
    """A live root that belongs to an account jacked does not track (an
    out-of-band `codex login`) has no slot to be captured into. Replacing it
    would lose that login's single-use refresh token, so the switch refuses
    and writes nothing: the root, the slots and the pointer stay as they were.
    (The Grok switch has the same rule.)"""
    base = tmp_path / ".codex"
    a = db.create_account("a@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="acct-A")
    t = db.create_account("t@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="acct-T")
    t_good = _auth("acct-T", email="t@x.com")
    stranger = _auth("acct-STRANGER", email="stranger@x.com")
    _write(sw.codex_slot_auth_path(t["id"], base), t_good)
    _write(sw.codex_slot_auth_path(a["id"], base), _auth("acct-A", email="a@x.com"))
    _write(base / "auth.json", stranger)
    db.set_active_account_id(t["id"], provider="codex")

    with pytest.raises(sw.CodexSwapError) as err:
        sw.swap_codex_account(db, a["id"], base=base)

    assert "Add it" in err.value.public_message
    assert json.loads((base / "auth.json").read_text()) == stranger
    assert json.loads(sw.codex_slot_auth_path(t["id"], base).read_text()) == t_good
    assert db.get_active_account_id(provider="codex") == t["id"]


@requires_posix_file_modes
def test_accounts_container_locked_0700(tmp_path):
    """Hardening: the accounts/ container (created at umask by mkdir) is 0700."""
    import os
    import stat

    base = tmp_path / ".codex"
    _write(base / "auth.json", _auth("acct-X"))
    sw.seed_codex_slot(5, base)
    container = base / "accounts"
    assert stat.S_IMODE(os.stat(container).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(container / "5").st_mode) == 0o700


def test_swap_forces_file_storage(tmp_path, db):
    """"auto" with a live auth.json is file-backed, so the swap pins "file".
    A "keyring" store is refused instead (test_codex_swap_guards.py)."""
    base = tmp_path / ".codex"
    (base).mkdir(parents=True)
    (base / "config.toml").write_text('cli_auth_credentials_store = "auto"\n')
    db.create_account("a@x.com", "t", 9999999999, provider="codex", organization_uuid="acct-A")
    db.create_account("b@x.com", "t", 9999999999, provider="codex", organization_uuid="acct-B")
    _write(base / "auth.json", _auth("acct-B", email="b@x.com"))
    _write(sw.codex_slot_auth_path(1, base), _auth("acct-A", email="a@x.com"))
    db.set_active_account_id(2, provider="codex")
    sw.swap_codex_account(db, 1, base=base)
    from jacked.codex.credentials import credential_store_mode
    assert credential_store_mode(base) == "file"


# --------------------------------------------------------------------------
# per-account CODEX_HOME launch
# --------------------------------------------------------------------------

def test_prepare_account_home_and_launch_env(tmp_path):
    base = tmp_path / ".codex"
    _write(sw.codex_slot_auth_path(1, base), _auth("acct-A"))
    env = sw.build_codex_launch_env(1, base=base, env={})
    assert env["CODEX_HOME"] == str(sw.codex_account_home(1, base))
    # the per-account home has the account's auth.json + a file-store config
    assert sw.codex_slot_auth_path(1, base).exists()
    from jacked.codex.credentials import credential_store_mode
    assert credential_store_mode(sw.codex_account_home(1, base)) == "file"


def test_prepare_account_home_missing_creds_raises(tmp_path):
    base = tmp_path / ".codex"
    base.mkdir()
    with pytest.raises(CodexSwapError):
        sw.prepare_codex_account_home(5, base=base)


# --------------------------------------------------------------------------
# import seeds the slot (M3 + M6 integration)
# --------------------------------------------------------------------------

def test_import_seeds_codex_slot(tmp_path, db, monkeypatch):
    from jacked.codex.accounts import import_codex_account

    base = tmp_path / ".codex"
    _write(base / "auth.json", _auth("acct-X", email="x@example.com"))
    monkeypatch.setenv("CODEX_HOME", str(base))
    acct = import_codex_account(db)
    # the new account's slot now holds the live auth.json
    assert sw.codex_slot_auth_path(acct["id"], base).exists()
    slot = json.loads(sw.codex_slot_auth_path(acct["id"], base).read_text())
    assert slot["tokens"]["account_id"] == "acct-X"


# --------------------------------------------------------------------------
# /accounts/{id}/use route dispatches Codex to the guardrailed swap
# --------------------------------------------------------------------------

def test_use_account_route_swaps_codex(tmp_path, db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from jacked.api.routes.auth import router

    base = tmp_path / ".codex"
    _write(base / "auth.json", _auth("acct-B", email="b@x.com"))
    monkeypatch.setenv("CODEX_HOME", str(base))

    # account 1 (A) is the target with a stored slot; account 2 (B) is live/active
    a = db.create_account("a@x.com", "atok", 9999999999, provider="codex",
                          organization_uuid="acct-A")
    _write(sw.codex_slot_auth_path(a["id"], base), _auth("acct-A", email="a@x.com"))
    b = db.create_account("b@x.com", "btok", 9999999999, provider="codex",
                          organization_uuid="acct-B")
    db.set_active_account_id(b["id"], provider="codex")

    app = FastAPI()
    app.include_router(router, prefix="/api/auth")
    app.state.db = db
    client = TestClient(app)

    def active_ids():
        return [r["id"] for r in client.get("/api/auth/accounts").json() if r["is_active_account"]]

    assert active_ids() == [b["id"]]
    resp = client.post(f"/api/auth/accounts/{a['id']}/use")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["provider"] == "codex"
    assert body["restart_required"] is True
    assert db.get_active_account_id("codex") == a["id"]
    # root now holds account A
    root = json.loads((base / "auth.json").read_text())
    assert root["tokens"]["account_id"] == "acct-A"
    assert active_ids() == [a["id"]]

    # Signing in outside Jacked can leave the saved selection pointing at A.
    _write(base / "auth.json", _auth("acct-B", email="b@x.com"))
    assert active_ids() == [b["id"]]
    _write(base / "auth.json", _auth("", email="b@x.com"))
    assert active_ids() == []  # No team badge for a personal login with the same email.
    _write(base / "auth.json", _auth("acct-B", email="b@x.com"))
    (base / "config.toml").write_text('cli_auth_credentials_store = "keyring"\n')
    assert active_ids() == []


# --------------------------------------------------------------------------
# sync_active_slot_from_live: the timer copy of a rotated live login
# --------------------------------------------------------------------------

def _active_codex(db, base, org="acct-A", email="a@x.com"):
    a = db.create_account(email, "t", 9999999999, provider="codex", organization_uuid=org)
    db.set_active_account_id(a["id"], provider="codex")
    _write(sw.codex_slot_auth_path(a["id"], base), _auth(org, email))
    return a


def test_sync_without_codex_leaves_the_home_absent(tmp_path, db):
    base = tmp_path / ".codex"
    assert sw.sync_active_slot_from_live(db, base) is False
    assert not base.exists()


def test_sync_copies_a_rotated_live_login_into_the_active_slot(tmp_path, db):
    """Codex spends its refresh token and writes a new one into auth.json. The
    slot is then the spent copy, and a later switch back would replay it."""
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    rotated = _auth("acct-A", "a@x.com", last_refresh="2026-07-01T00:00:00Z")
    rotated["tokens"]["refresh_token"] = "refresh-rotated"
    _write(base / "auth.json", rotated)

    assert sw.sync_active_slot_from_live(db, base) is True
    slot = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert slot["tokens"]["refresh_token"] == "refresh-rotated"
    assert sw.sync_active_slot_from_live(db, base) is False


@pytest.mark.parametrize("disabled,org", [(False, "acct-B"), (True, "acct-B"), (False, "")])
def test_sync_follows_only_an_enabled_exact_external_login(tmp_path, db, disabled, org):
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    b = db.create_account("b@x.com", "t", 9999999999, provider="codex", organization_uuid=org)
    if disabled:
        db.update_account(b["id"], is_active=0)
    before = sw.codex_slot_auth_path(a["id"], base).read_bytes()
    live = _auth("acct-B", "b@x.com")
    _write(base / "auth.json", live)

    follow = not disabled and org == "acct-B"
    assert sw.sync_active_slot_from_live(db, base) is follow
    assert db.get_active_account_id("codex") == (b if follow else a)["id"]
    assert sw.codex_slot_auth_path(a["id"], base).read_bytes() == before
    assert bool(db.get_account(b["id"])["is_active"]) is not disabled
    slot = sw.codex_slot_auth_path(b["id"], base)
    if follow:
        assert json.loads(slot.read_text()) == live
    else:
        assert not slot.exists()


def test_sync_never_copies_another_account_into_the_active_slot(tmp_path, db):
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    _write(base / "auth.json", _auth("acct-STRANGER", "s@x.com"))

    assert sw.sync_active_slot_from_live(db, base) is False
    slot = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert slot["tokens"]["account_id"] == "acct-A"


def test_sync_skips_while_a_swap_holds_the_lock(tmp_path, db):
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    rotated = _auth("acct-A", "a@x.com", last_refresh="2026-07-01T00:00:00Z")
    rotated["tokens"]["refresh_token"] = "refresh-rotated"
    _write(base / "auth.json", rotated)

    with sw._codex_swap_lock(base):
        assert sw.sync_active_slot_from_live(db, base) is False
    slot = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert slot["tokens"]["refresh_token"] == "refresh-acct-A"


def test_sync_does_nothing_under_keyring_storage(tmp_path, db):
    """Under the keyring the file is not the live credential. Copying it would
    store a login that Codex no longer uses."""
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    (base / "config.toml").write_text('cli_auth_credentials_store = "keyring"\n')
    rotated = _auth("acct-A", "a@x.com", last_refresh="2026-07-01T00:00:00Z")
    rotated["tokens"]["refresh_token"] = "refresh-rotated"
    _write(base / "auth.json", rotated)

    assert sw.sync_active_slot_from_live(db, base) is False
    slot = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert slot["tokens"]["refresh_token"] == "refresh-acct-A"


# --------------------------------------------------------------------------
# A copy of the live login never moves a slot backward (CRED-2)
# --------------------------------------------------------------------------

def test_sync_never_puts_an_older_root_over_a_slot_that_a_launch_rotated(tmp_path, db):
    """`jacked codex launch` runs Codex with CODEX_HOME = the slot, so Codex can
    rotate the slot. The root then holds the spent token of the same account."""
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    slot = _auth("acct-A", "a@x.com", last_refresh="2026-07-02T00:00:00Z")
    slot["tokens"]["refresh_token"] = "refresh-launched"
    _write(sw.codex_slot_auth_path(a["id"], base), slot)
    _write(base / "auth.json", _auth("acct-A", "a@x.com", last_refresh="2026-07-01T00:00:00Z"))

    assert sw.sync_active_slot_from_live(db, base) is False
    stored = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert stored["tokens"]["refresh_token"] == "refresh-launched"


def test_sync_skips_when_the_order_cannot_be_proven(tmp_path, db):
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    live = _auth("acct-A", "a@x.com", last_refresh=None)
    live["tokens"]["refresh_token"] = "refresh-unknown-age"
    _write(base / "auth.json", live)

    assert sw.sync_active_slot_from_live(db, base) is False
    stored = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert stored["tokens"]["refresh_token"] == "refresh-acct-A"


def test_sync_fills_a_slot_that_holds_no_refresh_token(tmp_path, db):
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    _write(sw.codex_slot_auth_path(a["id"], base), {"auth_mode": "chatgpt"})
    _write(base / "auth.json", _auth("acct-A", "a@x.com", last_refresh=None))

    assert sw.sync_active_slot_from_live(db, base) is True
    stored = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert stored["tokens"]["refresh_token"] == "refresh-acct-A"


def test_swap_does_not_capture_an_older_root_over_a_newer_outgoing_slot(tmp_path, db):
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    launched = _auth("acct-A", "a@x.com", last_refresh="2026-07-02T00:00:00Z")
    launched["tokens"]["refresh_token"] = "refresh-launched"
    _write(sw.codex_slot_auth_path(a["id"], base), launched)
    _write(base / "auth.json", _auth("acct-A", "a@x.com", last_refresh="2026-07-01T00:00:00Z"))
    b = db.create_account("b@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="acct-B")
    _write(sw.codex_slot_auth_path(b["id"], base), _auth("acct-B", "b@x.com"))

    result = sw.swap_codex_account(db, b["id"], base=base)

    assert result.captured_outgoing is False and result.outgoing_id == a["id"]
    stored = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert stored["tokens"]["refresh_token"] == "refresh-launched"


# --------------------------------------------------------------------------
# A disabled account is still a stored account (CRED-1)
# --------------------------------------------------------------------------

def test_sync_still_copies_the_live_login_of_a_disabled_account(tmp_path, db):
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    db.update_account(a["id"], is_active=0)
    rotated = _auth("acct-A", "a@x.com", last_refresh="2026-07-01T00:00:00Z")
    rotated["tokens"]["refresh_token"] = "refresh-rotated"
    _write(base / "auth.json", rotated)

    assert sw.sync_active_slot_from_live(db, base) is True
    stored = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert stored["tokens"]["refresh_token"] == "refresh-rotated"


def test_swap_captures_the_live_login_of_a_disabled_account(tmp_path, db):
    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    db.update_account(a["id"], is_active=0)
    rotated = _auth("acct-A", "a@x.com", last_refresh="2026-07-01T00:00:00Z")
    rotated["tokens"]["refresh_token"] = "refresh-rotated"
    _write(base / "auth.json", rotated)
    b = db.create_account("b@x.com", "t", 9999999999, provider="codex",
                          organization_uuid="acct-B")
    _write(sw.codex_slot_auth_path(b["id"], base), _auth("acct-B", "b@x.com"))

    result = sw.swap_codex_account(db, b["id"], base=base)

    assert result.captured_outgoing is True and result.outgoing_id == a["id"]
    stored = json.loads(sw.codex_slot_auth_path(a["id"], base).read_text())
    assert stored["tokens"]["refresh_token"] == "refresh-rotated"


# --------------------------------------------------------------------------
# The swap lock (CRED-5)
# --------------------------------------------------------------------------

def test_swap_lock_without_a_pid_file_is_kept_while_it_is_new(tmp_path, monkeypatch):
    base = tmp_path / ".codex"
    lock_dir = base / ".jacked-codex-swap.lock"
    lock_dir.mkdir(parents=True)
    monkeypatch.setattr(sw.time, "sleep", lambda _delay: None)

    with sw._codex_swap_lock(base, retries=2) as acquired:
        assert acquired is False
    assert lock_dir.exists()


def test_swap_lock_without_a_pid_file_is_broken_when_it_is_old(tmp_path):
    import time as _time

    base = tmp_path / ".codex"
    lock_dir = base / ".jacked-codex-swap.lock"
    lock_dir.mkdir(parents=True)
    old = _time.time() - 60
    os.utime(lock_dir, (old, old))

    with sw._codex_swap_lock(base, retries=2) as acquired:
        assert acquired is True
        assert (lock_dir / "pid").read_text() == str(os.getpid())
    assert not lock_dir.exists()


def test_swap_lock_is_not_taken_when_its_pid_cannot_be_written(tmp_path, monkeypatch):
    from jacked import pid_lockdir

    base = tmp_path / ".codex"

    def _fail(_path):
        raise OSError("disk full")

    monkeypatch.setattr(pid_lockdir, "_write_pid", _fail)
    with sw._codex_swap_lock(base, retries=3) as acquired:
        assert acquired is False
    assert not (base / ".jacked-codex-swap.lock").exists()


def test_swap_lock_holder_never_removes_a_lock_another_process_took(tmp_path):
    base = tmp_path / ".codex"
    lock_dir = base / ".jacked-codex-swap.lock"
    with sw._codex_swap_lock(base) as acquired:
        assert acquired is True
        (lock_dir / "pid").write_text("999999")
    assert lock_dir.exists()


def test_launch_codex_on_windows_uses_subprocess_run_not_execvpe(tmp_path, db, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import patch

    base = tmp_path / ".codex"
    acct = _active_codex(db, base)
    spaced_cmd = str(tmp_path / "Alice Smith" / "npm" / "codex.cmd")
    ran = []

    monkeypatch.setattr(sw.sys, "platform", "win32")
    monkeypatch.setattr("jacked._findbin_paths.sys.platform", "win32")
    monkeypatch.setattr("jacked._findbin_paths.system_program", lambda n: f"C:\\Windows\\System32\\{n}.exe")

    def fake_run(argv, **kwargs):
        ran.append((argv, kwargs.get("env", {})))
        return SimpleNamespace(returncode=0)

    with patch.object(sw.subprocess, "run", side_effect=fake_run), \
            patch.object(sw.os, "execvpe", side_effect=AssertionError("os.execvpe must not be called on win32")):
        try:
            sw.launch_codex(acct["id"], ["--model", "o3"], base=base, env={"PATH": ""}, codex_bin=spaced_cmd)
            assert False, "expected SystemExit"
        except SystemExit as exc:
            assert exc.code == 0

    assert len(ran) == 1
    assert ran[0][0] == ["C:\\Windows\\System32\\cmd.exe", "/d", "/c", spaced_cmd, "--model", "o3"]
    assert ran[0][1]["CODEX_HOME"] == str(sw.codex_account_home(acct["id"], base))


# --------------------------------------------------------------------------
# A sign-out in Codex kills the saved copy of that login too
# --------------------------------------------------------------------------

def test_use_account_after_a_codex_sign_out_checks_the_signed_out_login(tmp_path, db, monkeypatch):
    import asyncio

    from jacked.api import antigravity_accounts, provider_accounts

    base = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(base))
    a = _active_codex(db, base)
    b = db.create_account("b@x.com", "t", 9999999999, provider="codex", organization_uuid="acct-B")
    _write(sw.codex_slot_auth_path(b["id"], base), _auth("acct-B", "b@x.com"))
    (base / "config.toml").write_text('cli_auth_credentials_store = "file"\n')
    checked = []
    monkeypatch.setattr(antigravity_accounts, "schedule_initial_usage_fetch",
                        lambda app, _db, account_id: checked.append((app, account_id)))

    def use(account):
        response = asyncio.run(provider_accounts.switch(db, account, "app"))
        return json.loads(response.body)["message"]

    # Codex deleted auth.json on sign-out, so the switch has no live login to save.
    assert "a@x.com" in use(b)
    assert checked == [("app", a["id"])]
    # An ordinary switch, with B live: nothing was signed out.
    assert "a@x.com" not in use(a) and "b@x.com" not in use(b)
    assert len(checked) == 1
    # `codex login` for A signs B out first, and leaves A live.
    _write(base / "auth.json", _auth("acct-A", "a@x.com"))
    assert "b@x.com" in use(a)
    assert checked[1:] == [("app", b["id"])]
    # The way back to the account that was signed out is not a plain success.
    (base / "auth.json").unlink()
    assert "had signed out of this account" in use(a)


def test_codex_use_in_a_terminal_names_the_signed_out_account(tmp_path, db, monkeypatch):
    from click.testing import CliRunner

    from jacked import cli

    base = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(base))
    monkeypatch.setattr(cli, "_codex_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    _active_codex(db, base)
    b = db.create_account("b@x.com", "t", 9999999999, provider="codex", organization_uuid="acct-B")
    _write(sw.codex_slot_auth_path(b["id"], base), _auth("acct-B", "b@x.com"))
    (base / "config.toml").write_text('cli_auth_credentials_store = "file"\n')

    shown = CliRunner().invoke(cli.main, ["codex", "use", str(b["id"])])
    assert shown.exit_code == 0 and "a@x.com" in shown.output


def test_swap_refuses_a_revoked_login_until_a_new_sign_in(tmp_path, db):
    from jacked.codex.usage_rpc import REVOKED

    base = tmp_path / ".codex"
    a = _active_codex(db, base)
    live = _auth("acct-A", "a@x.com")
    _write(base / "auth.json", live)
    b = db.create_account("b@x.com", "t", 9999999999, provider="codex", organization_uuid="acct-B")
    slot = sw.codex_slot_auth_path(b["id"], base)
    _write(slot, _auth("acct-B", "b@x.com"))
    assert sw.swap_codex_account(db, b["id"], base=base).ok
    db.record_account_error(b["id"], REVOKED)

    # The switch away writes B's dead login into its slot again: not a sign-in.
    assert sw.swap_codex_account(db, a["id"], base=base).captured_outgoing
    with pytest.raises(CodexSwapError, match="Re-auth") as refused:
        sw.swap_codex_account(db, b["id"], base=base)
    assert refused.value.reason == "slot_revoked"
    assert json.loads((base / "auth.json").read_text()) == live

    # The old error is still on the row after a new sign-in.
    _write(slot, {**_auth("acct-B", "b@x.com"), "last_refresh": "2999-01-01T00:00:00Z"})
    assert sw.swap_codex_account(db, b["id"], base=base).ok
