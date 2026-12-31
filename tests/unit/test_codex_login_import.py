"""Isolated-home device-auth multi-account login & re-auth for OpenAI Codex."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jacked.api.routes.auth import router
from jacked.codex import login_import as cli_login
from jacked.codex.accounts import import_codex_account
from jacked.codex.credentials import credential_store_mode
from jacked.codex.switching import codex_slot_auth_path
from jacked.web import external_login as el
from jacked.web.database import Database
from tests.unit.test_codex_add import _auth_json


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "jacked.db"))
    yield d
    d.close()


@pytest.fixture
def codex_env(tmp_path, monkeypatch):
    home = tmp_path / ".codex"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr("jacked.web.browser_launch.PROFILE_ROOT", tmp_path / "profiles")
    return home


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(router, prefix="/api/auth")
    app.state.db = db
    return TestClient(app)


class _CodexLogins(list):
    """Records started external logins and replays completion."""

    def __init__(self):
        super().__init__()
        self.hooks = []

    def finish(self, outcome="signed_in", auth=None):
        prepare, on_exit, on_code = self.hooks[-1]
        env, args = prepare()
        if auth is not None:
            (Path(env["CODEX_HOME"]) / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
        on_exit(outcome)
        return env, args, on_code


@pytest.fixture
def codex_logins(monkeypatch):
    calls = _CodexLogins()

    def _fake(provider, account, _db, **kwargs):
        calls.append((provider, account.get("id"), account.get("email")))
        calls.hooks.append((kwargs.get("prepare"), kwargs.get("on_exit"), kwargs.get("on_code")))
        return {
            "profile_login": True,
            "provider": provider,
            "verification_url": "https://auth.openai.com/codex/device",
            "user_code": "2A1D-EFVFL",
            "message": "The Codex sign-in opened in this account's browser profile.",
        }

    monkeypatch.setattr("jacked.web.external_login.start_provider_login", _fake)
    return calls


def test_prepare_login_env_places_home_under_accounts_and_forces_file_store(codex_env):
    name = cli_login.new_login_name()
    env, extra = cli_login.prepare_login_env(codex_env, name=name)
    sign_home = Path(env["CODEX_HOME"])
    assert extra == ()
    assert sign_home.parent == codex_env / "accounts"
    assert credential_store_mode(sign_home) == "file"
    cli_login.discard_login_dir(codex_env, name=name)
    assert not sign_home.exists()


def test_extract_device_code_parses_ansi_code_without_logging(caplog):
    caplog.set_level("DEBUG", logger="jacked.web.external_login")
    line = "   \x1b[94m2A1D-EFVFL\x1b[0m\n"
    assert el._extract_device_code(line) == "2A1D-EFVFL"
    assert el._extract_device_code("Enter this one-time code") is None
    assert "2A1D-EFVFL" not in caplog.text


def test_start_provider_login_returns_codex_device_code(tmp_path, monkeypatch):
    monkeypatch.setattr("jacked.web.browser_launch.PROFILE_ROOT", tmp_path / "profiles")

    class _Proc:
        def __init__(self):
            import io

            self.stdout = io.StringIO(
                "1. Open this link\n"
                "   \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m\n"
                "2. Enter this one-time code\n"
                "   \x1b[94mZX9K-7QWER\x1b[0m\n"
            )
            self.pid = 9191

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    seen = []
    with patch.object(el, "find_bin", return_value="/usr/bin/codex"), \
            patch.object(el.subprocess, "Popen", return_value=_Proc()), \
            patch("jacked.web.browser_launch.open_auth_url", return_value=SimpleNamespace(mode="profile")):
        res = el.start_provider_login(
            "codex",
            {"email": "pending@codex.login", "id": "pending"},
            db=None,
            env={},
            on_code=lambda u, c: seen.append((u, c)),
            wait_for_code_seconds=2.0,
        )
    assert res["verification_url"] == "https://auth.openai.com/codex/device"
    assert res["user_code"] == "ZX9K-7QWER"
    assert seen == [("https://auth.openai.com/codex/device", "ZX9K-7QWER")]


def test_import_known_cli_login_syncs_only_its_workspace(client, db, codex_env, codex_logins):
    live = codex_env / "auth.json"
    current = _auth_json(account_id="current")
    live.write_text(json.dumps(current))
    account = import_codex_account(db, home=codex_env)
    live.write_text(json.dumps(_auth_json(account_id="other")))
    other = import_codex_account(db, home=codex_env, make_active=True)
    other_slot = codex_slot_auth_path(other["id"], codex_env)
    before = other_slot.read_bytes()

    current["tokens"]["refresh_token"] = "rotated"
    current["last_refresh"] = "2026-06-28T21:18:58Z"
    live.write_text(json.dumps(current))
    original = live.read_bytes()
    with patch("jacked.api.antigravity_accounts.schedule_initial_usage_fetch") as fetch:
        for _ in range(2):
            resp = client.post("/api/auth/accounts/add?provider=codex")
            assert resp.status_code == 200
            assert resp.json()["imported"] is True
            assert resp.json()["account_id"] == account["id"]
            assert fetch.call_args.args[2] == account["id"]
    assert not codex_logins
    assert len(db.list_accounts()) == 2
    assert db.get_active_account_id("codex") == account["id"]
    assert json.loads(codex_slot_auth_path(account["id"], codex_env).read_text()) == current
    assert live.read_bytes() == original
    assert other_slot.read_bytes() == before


def test_import_refuses_to_replace_newer_slot(client, db, codex_env, codex_logins):
    live = codex_env / "auth.json"
    live.write_text(json.dumps(_auth_json()))
    account = import_codex_account(db, home=codex_env)
    slot = codex_slot_auth_path(account["id"], codex_env)
    saved = slot.read_bytes()
    stale = _auth_json()
    stale["tokens"]["refresh_token"] = "spent"
    stale["last_refresh"] = "2026-06-26T21:18:58Z"
    live.write_text(json.dumps(stale))

    resp = client.post("/api/auth/accounts/add?provider=codex")

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CODEX_IMPORT_CONFLICT"
    assert not codex_logins
    assert slot.read_bytes() == saved
    assert db.get_active_account_id("codex") is None


def test_failed_import_does_not_leave_an_empty_account(client, db, codex_env, codex_logins):
    (codex_env / "auth.json").write_text(json.dumps(_auth_json()))
    with patch("jacked.codex.switching._atomic_write_json", side_effect=PermissionError):
        resp = client.post("/api/auth/accounts/add?provider=codex")
    assert resp.status_code == 409
    assert not db.list_accounts(include_inactive=True)
    assert not codex_logins


def test_adding_second_codex_account_keeps_live_active_account(client, db, codex_env, codex_logins):
    (codex_env / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
    (codex_env / "auth.json").write_text(
        json.dumps(_auth_json(email="one@example.com", account_id="acct-1")),
        encoding="utf-8",
    )
    first = import_codex_account(db, home=codex_env, make_active=True)

    resp = client.post("/api/auth/accounts/add?provider=codex&new_login=true")
    assert resp.status_code == 200
    body = resp.json()
    assert body["profile_login"] is True
    assert body["needs_login"] is True
    assert body["user_code"] == "2A1D-EFVFL"

    codex_logins.finish(auth=_auth_json(email="two@example.com", account_id="acct-2"))
    rows = [a for a in db.list_accounts() if a["provider"] == "codex"]
    assert sorted(a["email"] for a in rows) == ["one@example.com", "two@example.com"]
    assert db.get_active_account_id("codex") == first["id"]
    live = json.loads((codex_env / "auth.json").read_text(encoding="utf-8"))
    assert live["tokens"]["account_id"] == "acct-1"
    two = next(a for a in rows if a["email"] == "two@example.com")
    assert codex_slot_auth_path(two["id"], codex_env).is_file()


def test_new_login_true_skips_live_import_when_untracked(client, db, codex_env, codex_logins):
    (codex_env / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
    (codex_env / "auth.json").write_text(
        json.dumps(_auth_json(email="live@example.com", account_id="acct-live")),
        encoding="utf-8",
    )
    resp = client.post("/api/auth/accounts/add?provider=codex&new_login=true")
    assert resp.status_code == 200
    assert resp.json()["profile_login"] is True
    assert codex_logins == [("codex", "pending", "pending@codex.login")]


def test_codex_reauth_verifies_identity_match(db, codex_env, codex_logins):
    (codex_env / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
    (codex_env / "auth.json").write_text(
        json.dumps(_auth_json(email="right@example.com", account_id="acct-r")),
        encoding="utf-8",
    )
    acct = import_codex_account(db, home=codex_env, make_active=True)
    live_before = (codex_env / "auth.json").read_bytes()
    slot_before = codex_slot_auth_path(acct["id"], codex_env).read_bytes()

    payload = _finish_isolated(
        db, codex_env, _auth_json(email="wrong@example.com", account_id="acct-w"), target_id=acct["id"]
    )
    assert payload["ok"] is False
    assert "wrong@example.com" in payload["message"]
    assert "right@example.com" in payload["message"]
    assert (codex_env / "auth.json").read_bytes() == live_before
    assert codex_slot_auth_path(acct["id"], codex_env).read_bytes() == slot_before


def test_a_re_auth_of_the_live_account_says_that_codex_still_runs_its_old_login(
    db, codex_env, monkeypatch
):
    """#516: jacked writes the live auth.json itself here, so a Codex daemon
    that runs keeps the login it started with. The result must say so, and
    the daemon is read, never restarted, without a yes."""
    from jacked.codex import daemon

    (codex_env / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
    one = _auth_json(email="one@example.com", account_id="acct-1")
    (codex_env / "auth.json").write_text(json.dumps(one), encoding="utf-8")
    acct = import_codex_account(db, home=codex_env, make_active=True)
    asked = []

    def sync(email, *, restart, changed, **_kwargs):
        asked.append((email, restart, changed))
        return daemon.NEEDS_RESTART

    monkeypatch.setattr(daemon, "sync_daemon", sync)

    live = _finish_isolated(db, codex_env, one, target_id=acct["id"])
    other = _finish_isolated(db, codex_env, _auth_json(email="two@example.com", account_id="acct-2"))

    assert live["live"] is True
    assert (live["codex_daemon"], live["codex_daemon_stale"]) == ("needs_restart", True)
    assert f"`jacked codex use {acct['id']} --restart`" in live["message"]
    assert asked == [("one@example.com", False, True)]
    assert other["live"] is False and other["codex_daemon"] is None


def _finish_isolated(db, codex_env, auth, target_id=None):
    """Run one isolated sign-in that wrote *auth*, and finish it."""
    name = cli_login.new_login_name()
    env, _ = cli_login.prepare_login_env(codex_env, name=name)
    (Path(env["CODEX_HOME"]) / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
    return cli_login.finish_login(db, "signed_in", target_id=target_id, home=codex_env, name=name)


@pytest.mark.parametrize(
    "email, workspace",
    [("two@example.com", "acct-1"), ("one@example.com", "acct-2")],
    ids=["another-seat-same-workspace", "same-email-another-workspace"],
)
def test_a_new_sign_in_never_writes_over_another_account(db, codex_env, email, workspace):
    """An Add that matches a stored row on email or workspace alone is a new account.

    Two seats of one ChatGPT Team share chatgpt_account_id, and one person can
    sign in to two workspaces: matching on either alone wrote the new login's
    tokens into the first account's slot and over the live login.
    """
    (codex_env / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
    (codex_env / "auth.json").write_text(
        json.dumps(_auth_json(email="one@example.com", account_id="acct-1")), encoding="utf-8"
    )
    first = import_codex_account(db, home=codex_env, make_active=True)
    live_before = (codex_env / "auth.json").read_bytes()

    payload = _finish_isolated(db, codex_env, _auth_json(email=email, account_id=workspace))

    assert payload["ok"] is True and payload["created"] is True and payload["live"] is False
    assert payload["account_id"] != first["id"]
    kept = json.loads(codex_slot_auth_path(first["id"], codex_env).read_text(encoding="utf-8"))
    assert kept["tokens"]["account_id"] == "acct-1"
    assert db.get_account(first["id"])["organization_uuid"] == "acct-1"
    assert (codex_env / "auth.json").read_bytes() == live_before
    # The live login is the second account now: the swap's capture and the
    # usage poll must map it to its own row, not to the first.
    from jacked.codex.credentials import extract_identity
    from jacked.codex.switching import find_codex_account_id

    ident = extract_identity(_auth_json(email=email, account_id=workspace))
    assert find_codex_account_id(db, ident) == payload["account_id"]


@pytest.mark.parametrize(
    "config, live",
    [('cli_auth_credentials_store = "auto"\n', None), ('cli_auth_credentials_store = "file"\n', b"{not json")],
    ids=["auto-store-login-in-keyring", "live-auth-json-mid-write"],
)
def test_a_sign_in_never_replaces_a_live_login_it_cannot_read(db, codex_env, config, live):
    """"No readable auth.json" is not "nobody is signed in": leave the live login and config alone."""
    (codex_env / "config.toml").write_text(config, encoding="utf-8")
    if live is not None:
        (codex_env / "auth.json").write_bytes(live)
    config_before = (codex_env / "config.toml").read_bytes()

    payload = _finish_isolated(db, codex_env, _auth_json(email="iso@example.com", account_id="acct-iso"))

    assert payload["ok"] is True and payload["live"] is False
    assert (codex_env / "config.toml").read_bytes() == config_before
    if live is None:
        assert not (codex_env / "auth.json").exists()
    else:
        assert (codex_env / "auth.json").read_bytes() == live


@pytest.mark.parametrize("failure", ["cancelled", "lock_busy", "slot_write_fails", "slot_setup_fails"])
def test_a_failed_sign_in_leaves_no_card_and_no_copy_of_the_login(db, codex_env, monkeypatch, failure):
    """A sign-in that does not finish must leave no card with no login behind
    it, and no copy of the signed-in tokens in the throwaway sign-in home."""
    (codex_env / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
    name = cli_login.new_login_name()
    env, _ = cli_login.prepare_login_env(codex_env, name=name)
    sign_in_home = Path(env["CODEX_HOME"])
    (sign_in_home / "auth.json").write_text(
        json.dumps(_auth_json(email="new@example.com", account_id="acct-new")), encoding="utf-8"
    )
    if failure == "lock_busy":
        @contextmanager
        def _busy(_root):
            yield False

        monkeypatch.setattr(cli_login, "_codex_swap_lock", _busy)
    elif failure == "slot_write_fails":
        def _disk_full(_path, _data):
            raise OSError("disk full")

        monkeypatch.setattr(cli_login, "_atomic_write_json", _disk_full)
    elif failure == "slot_setup_fails":  # the tokens are in the slot already
        def _read_only(_home):
            raise OSError("read-only config.toml")

        monkeypatch.setattr(cli_login, "ensure_file_storage", _read_only)

    outcome = "cancelled" if failure == "cancelled" else "signed_in"
    payload = cli_login.finish_login(db, outcome, home=codex_env, name=name)

    assert payload["ok"] is False and payload["message"]
    assert db.list_accounts(include_inactive=True) == []
    assert not sign_in_home.exists()
    assert not (codex_env / "auth.json").exists()
    assert not list((codex_env / "accounts").glob("[0-9]*/auth.json"))  # no slot outlives its card


def test_keyring_root_store_is_never_overwritten_during_isolated_login(db, codex_env):
    (codex_env / "config.toml").write_text('cli_auth_credentials_store = "keyring"\n', encoding="utf-8")
    name = cli_login.new_login_name()
    env, _ = cli_login.prepare_login_env(codex_env, name=name)
    (Path(env["CODEX_HOME"]) / "auth.json").write_text(
        json.dumps(_auth_json(email="iso@example.com", account_id="acct-iso")),
        encoding="utf-8",
    )
    payload = cli_login.finish_login(db, "signed_in", home=codex_env, name=name)
    assert payload["ok"] is True
    assert payload["live"] is False
    assert credential_store_mode(codex_env) == "keyring"
    assert not (codex_env / "auth.json").exists()
