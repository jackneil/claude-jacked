"""Tests for jacked.antigravity.login_import (isolated-home OAuth & finish_login)."""

from __future__ import annotations

import json
import os
import time
from unittest.mock import patch

import pytest

from jacked.antigravity import accounts, login_import, store
from jacked.providers import ANTIGRAVITY
from jacked.web.database import Database


def _tok(email: str, rt: str = "1//rt") -> str:
    return json.dumps({
        "access_token": "ya29.at",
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


def test_prepare_login_env_creates_isolated_home_and_prunes_stale(tmp_path):
    root = store.antigravity_cli_dir(tmp_path)
    stale = login_import.login_dir(root, ".sign-in-old")
    stale.mkdir(parents=True)
    old_ts = time.time() - (25 * 3600)
    os.utime(stale, (old_ts, old_ts))

    env, extra_args = login_import.prepare_login_env(root=root, name=".sign-in-new")
    assert extra_args == ()
    expected_home = str(login_import.login_dir(root, ".sign-in-new"))
    assert env["HOME"] == expected_home
    assert env["USERPROFILE"] == expected_home
    assert env[store.FORCE_FILE_ENV] == "1"
    assert not stale.exists()
    login_import.discard_login_dir(root=root, name=".sign-in-new")
    assert not login_import.login_dir(root=root, name=".sign-in-new").exists()


def test_finish_login_preserves_existing_live_slot_for_second_account(db):
    store.write_live_token_raw(_tok("first@gmail.com", rt="1//r1"))
    first, _ = accounts.import_live_antigravity(db)

    name = login_import.new_login_name()
    login_import.prepare_login_env(name=name)
    home_dir = login_import.login_dir(name=name)
    store.write_live_token_raw(_tok("second@gmail.com", rt="1//r2"), home=home_dir)

    res = login_import.finish_login(db, "signed_in", name=name)
    assert res["ok"] is True
    assert res["provider"] == ANTIGRAVITY
    assert res["email"] == "second@gmail.com"
    assert res["live"] is False
    # Live store remains first@gmail.com!
    assert json.loads(store.read_live_token_raw())["email"] == "first@gmail.com"
    assert db.get_active_account_id(provider=ANTIGRAVITY) == first["id"]
    assert not home_dir.exists()


def test_finish_login_reauth_refuses_mismatched_email(tmp_path, db):
    root = store.antigravity_cli_dir(tmp_path)
    first, _ = accounts.upsert_antigravity_slot(
        db, email="expected@gmail.com", raw_json=_tok("expected@gmail.com", rt="1//r1"),
        root=root, make_active=True,
    )
    name = login_import.new_login_name()
    login_import.prepare_login_env(root=root, name=name)
    store.write_live_token_raw(
        _tok("wrong@gmail.com", rt="1//r9"),
        home=login_import.login_dir(root=root, name=name),
    )

    res = login_import.finish_login(db, "signed_in", target_id=first["id"], root=root, name=name)
    assert res["ok"] is False
    assert "expected@gmail.com" in res["message"]
    assert not login_import.login_dir(root=root, name=name).exists()


def test_finish_login_failure_outcomes_clean_up_dir(tmp_path, db):
    root = store.antigravity_cli_dir(tmp_path)
    for outcome in ("failed", "timed_out", "no_browser"):
        name = login_import.new_login_name()
        login_import.prepare_login_env(root=root, name=name)
        res = login_import.finish_login(db, outcome, root=root, name=name)
        assert res["ok"] is False and res["provider"] == ANTIGRAVITY
        assert not login_import.login_dir(root=root, name=name).exists()


def test_run_antigravity_login_captures_url_and_imports_slot(tmp_path, db):
    root = store.antigravity_cli_dir(tmp_path)
    urls = []

    class _FakeProc:
        def __init__(self, env):
            import io
            self.returncode = 0
            home = env["HOME"]
            store.write_live_token_raw(_tok("cli@gmail.com", rt="1//cli"), home=home)
            self.stdout = io.StringIO(
                "https://accounts.google.com/o/oauth2/auth?client_id=123&state=abc\n"
            )
            self.stderr = io.StringIO("")

        def poll(self):
            return 0

    with patch.object(login_import, "find_bin", return_value="/usr/local/bin/agy"), \
            patch.object(login_import.subprocess, "Popen", side_effect=lambda *a, **kw: _FakeProc(kw["env"])):
        out = login_import.run_antigravity_login(db, root=root, on_url=urls.append)

    assert out["account"]["email"] == "cli@gmail.com"
    assert out["verification_uri"] == "https://accounts.google.com/o/oauth2/auth?client_id=123&state=abc"
    assert urls == ["https://accounts.google.com/o/oauth2/auth?client_id=123&state=abc"]
