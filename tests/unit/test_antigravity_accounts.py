"""Tests for jacked.antigravity.accounts (import, swap, sync, validate, forget)."""

from __future__ import annotations

import json
import pytest

from jacked.antigravity import accounts, credentials, store
from jacked.providers import ANTIGRAVITY
from jacked.web.database import Database


def _tok(email: str, rt: str = "1//rt-a", at: str = "ya29.at-a") -> str:
    return json.dumps({
        "access_token": at,
        "refresh_token": rt,
        "token_type": "Bearer",
        "expiry": "2026-12-31T00:00:00Z",
        "email": email,
    })


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "jacked.db"))
    yield d
    d.close()


def test_import_live_stores_sentinel_in_db_and_lossless_slot_on_disk(tmp_path, db):
    root = store.antigravity_cli_dir(tmp_path)
    raw = _tok("one@gmail.com")
    store.write_live_token_raw(raw, home=tmp_path)

    acct, is_new = accounts.import_live_antigravity(db, root=root, home=tmp_path)
    assert is_new is True
    assert acct["provider"] == ANTIGRAVITY
    assert acct["email"] == "one@gmail.com"
    assert acct["access_token"] == accounts._MANAGED_TOKEN
    assert acct["refresh_token"] is None
    assert acct["expires_at"] == accounts.ANTIGRAVITY_EXPIRES_SENTINEL
    assert db.get_active_account_id(provider=ANTIGRAVITY) == acct["id"]

    slot_raw = credentials.load_slot_token(acct["id"], root=root)
    assert json.loads(slot_raw) == json.loads(raw)


def test_switch_captures_outgoing_and_refuses_unknown_live(tmp_path, db):
    root = store.antigravity_cli_dir(tmp_path)
    store.write_live_token_raw(_tok("one@gmail.com", rt="1//r1", at="at1"), home=tmp_path)
    a1, _ = accounts.import_live_antigravity(db, root=root, home=tmp_path)

    a2, _ = accounts.upsert_antigravity_slot(
        db, email="two@gmail.com", raw_json=_tok("two@gmail.com", rt="1//r2", at="at2"),
        root=root, make_active=False,
    )

    # Simulate agy silently refreshing access_token of live account 1.
    store.write_live_token_raw(_tok("one@gmail.com", rt="1//r1", at="at1-refreshed"), home=tmp_path)

    switched = accounts.switch_to_antigravity_slot(db, a2["id"], root=root, home=tmp_path)
    assert switched["id"] == a2["id"]
    assert db.get_active_account_id(provider=ANTIGRAVITY) == a2["id"]
    # Refreshed access_token from account 1 was preserved in slot 1.
    assert json.loads(credentials.load_slot_token(a1["id"], root=root))["access_token"] == "at1-refreshed"
    # Live store now holds account 2.
    assert json.loads(store.read_live_token_raw(home=tmp_path))["email"] == "two@gmail.com"

    # External untracked `agy login` must refuse switch rather than clobbering.
    store.write_live_token_raw(_tok("stranger@gmail.com", rt="1//r3", at="at3"), home=tmp_path)
    with pytest.raises(accounts.AntigravityAuthError, match="untracked"):
        accounts.switch_to_antigravity_slot(db, a1["id"], root=root, home=tmp_path)


def test_sync_validate_and_forget_slot(tmp_path, db):
    root = store.antigravity_cli_dir(tmp_path)
    store.write_live_token_raw(_tok("one@gmail.com", rt="1//r1"), home=tmp_path)
    a1, _ = accounts.import_live_antigravity(db, root=root, home=tmp_path)
    a2, _ = accounts.upsert_antigravity_slot(
        db, email="two@gmail.com", raw_json=_tok("two@gmail.com", rt="1//r2"),
        root=root, make_active=False,
    )

    # Live file externally changed to a2's credentials -> sync updates active pointer.
    store.write_live_token_raw(_tok("two@gmail.com", rt="1//r2"), home=tmp_path)
    synced = accounts.sync_active_slot_from_live(db, root=root, home=tmp_path)
    assert synced == a2["id"]
    assert db.get_active_account_id(provider=ANTIGRAVITY) == a2["id"]
    assert accounts.live_login_owner(db, root=root, home=tmp_path) == (True, db.get_account(a2["id"]))

    assert accounts.validate_antigravity_account(a1["id"], db, root=root, home=tmp_path)["valid"] is True

    accounts.forget_antigravity_slot(db, a2["id"], root=root)
    assert credentials.load_slot_token(a2["id"], root=root) is None
    assert db.get_active_account_id(provider=ANTIGRAVITY) is None
    assert accounts.validate_antigravity_account(a2["id"], db, root=root, home=tmp_path)["valid"] is False
