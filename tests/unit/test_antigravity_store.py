"""Tests for jacked.antigravity.store (OS keyring + file fallback)."""

from __future__ import annotations

import json
from unittest.mock import patch

from jacked.antigravity import store


def _sample_token(email: str = "dev@gmail.com") -> str:
    return json.dumps({
        "access_token": "ya29.access",
        "refresh_token": "1//refresh",
        "token_type": "Bearer",
        "expiry": "2026-12-31T00:00:00Z",
        "email": email,
    })


def test_force_file_env_uses_file_and_skips_keyring(tmp_path):
    raw = _sample_token()
    env = {store.FORCE_FILE_ENV: "1"}
    with patch.object(store, "write_keyring_token") as wk, \
            patch.object(store, "read_keyring_token") as rk:
        backend = store.write_live_token_raw(raw, home=tmp_path, env=env)
        loaded = store.read_live_token_raw(home=tmp_path, env=env)
    assert backend == "file"
    wk.assert_not_called()
    rk.assert_not_called()
    assert json.loads(loaded) == json.loads(raw)
    assert store.token_file_path(tmp_path).is_file()


def test_macos_go_keyring_base64_roundtrip():
    raw = _sample_token("mac@gmail.com")
    encoded = store._encode_macos_secret(raw)
    assert encoded.startswith(store.GO_KEYRING_B64_PREFIX)
    assert store._decode_macos_secret(encoded) == raw
    # Plain JSON fallback without prefix also decodes cleanly.
    assert store._decode_macos_secret(raw) == raw


def test_keyring_write_removes_stale_file_and_falls_back_on_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(store, "_FORCE_FILE_OVERRIDE", False)

    stale_file = store.token_file_path()
    stale_file.parent.mkdir(parents=True, exist_ok=True)
    stale_file.write_text('{"old": true}', encoding="utf-8")

    raw = _sample_token("keyring@gmail.com")
    with patch.object(store, "write_keyring_token", return_value=True):
        backend = store.write_live_token_raw(raw)
    assert backend == "keyring"
    assert not stale_file.exists()

    with patch.object(store, "write_keyring_token", return_value=False):
        backend = store.write_live_token_raw(raw)
    assert backend == "file"
    assert stale_file.is_file()


def test_read_falls_back_to_file_and_clear_clears_both(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(store, "_FORCE_FILE_OVERRIDE", False)

    raw = _sample_token("fallback@gmail.com")
    store._write_file_token(raw)
    with patch.object(store, "read_keyring_token", return_value=None):
        assert json.loads(store.read_live_token_raw()) == json.loads(raw)

    with patch.object(store, "delete_keyring_token", return_value=True) as dk:
        store.clear_live_token()
    dk.assert_called_once()
    assert not store.token_file_path().exists()


def test_extract_token_fields_reads_id_token_email():
    from jacked.antigravity.credentials import extract_token_fields

    fields = extract_token_fields(
        json.dumps(
            {
                "access_token": "at",
                "refresh_token": "rt",
                "id_token_email": "direct@gmail.com",
            }
        )
    )
    assert fields["email"] == "direct@gmail.com"

    nested = extract_token_fields(
        json.dumps({"token": {"access_token": "at2", "id_token_email": "nested@gmail.com"}})
    )
    assert nested["email"] == "nested@gmail.com"


def test_win32_cred_types_does_not_leak_ctypes_pointer_cache():
    import ctypes
    import sys
    import pytest

    if sys.platform != "win32":
        pytest.skip("Windows CredReadW structures only exist on win32")

    store._win32_cred_types()
    before = len(ctypes._pointer_type_cache)
    for _ in range(25):
        store._win32_cred_types()
    assert len(ctypes._pointer_type_cache) == before
