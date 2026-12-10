"""Live credential store for Google Antigravity (OS keyring + file fallback).

Matches ``agy`` CLI's ``composite_token_storage.go`` contract:
- When ``AGY_CLI_FORCE_FILE_TOKEN_STORAGE`` is truthy (or an explicit isolated
  ``home`` directory is passed), only ``<home>/.gemini/antigravity-cli/antigravity-oauth-token``
  is accessed and the OS keyring is never touched.
- Otherwise, ``zalando/go-keyring`` locations are tried first:
  - Windows Credential Manager: TargetName ``"gemini:antigravity"`` (UTF-8 blob)
  - macOS Keychain: service ``"gemini"``, account ``"antigravity"`` (``go-keyring-base64:`` prefix)
  - Linux Secret Service: ``secret-tool`` ``service=gemini username=antigravity``
  falling back to ``~/.gemini/antigravity-cli/antigravity-oauth-token`` if the
  OS keyring is unavailable or empty.
"""

from __future__ import annotations

import base64
import ctypes
from functools import cache
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Mapping

from jacked.atomic_io import atomic_write_text
from jacked.credentials.macos_store import _quoted, _unhex_if_needed

logger = logging.getLogger("jacked.antigravity.store")

KEYRING_SERVICE = "gemini"
KEYRING_USER = "antigravity"
KEYRING_TARGET = f"{KEYRING_SERVICE}:{KEYRING_USER}"
FORCE_FILE_ENV = "AGY_CLI_FORCE_FILE_TOKEN_STORAGE"
GO_KEYRING_B64_PREFIX = "go-keyring-base64:"
_FORCE_FILE_OVERRIDE: bool | None = None


def antigravity_root(home: Path | None = None) -> Path:
    """Return ``<home>/.gemini``."""
    base = Path(home) if home is not None else Path.home()
    return base / ".gemini"


def antigravity_cli_dir(home: Path | None = None) -> Path:
    """Return ``<home>/.gemini/antigravity-cli``."""
    return antigravity_root(home) / "antigravity-cli"


def token_file_path(home: Path | None = None) -> Path:
    """Return the Antigravity OAuth file fallback token path."""
    return antigravity_cli_dir(home) / "antigravity-oauth-token"


def is_force_file_storage(env: Mapping[str, str] | None = None) -> bool:
    """Return True when ``AGY_CLI_FORCE_FILE_TOKEN_STORAGE`` disables keyring."""
    if env is None and _FORCE_FILE_OVERRIDE is not None:
        return _FORCE_FILE_OVERRIDE
    source = os.environ if env is None else env
    raw = str(source.get(FORCE_FILE_ENV, "")).strip().lower()
    return raw in ("1", "true", "yes", "on")


def _encode_macos_secret(raw_json: str) -> str:
    b64 = base64.b64encode(raw_json.encode("utf-8")).decode("ascii")
    return f"{GO_KEYRING_B64_PREFIX}{b64}"


def _decode_macos_secret(raw: str) -> str:
    text = _unhex_if_needed(raw.strip())
    if text.startswith(GO_KEYRING_B64_PREFIX):
        payload = text[len(GO_KEYRING_B64_PREFIX) :].strip()
        return base64.b64decode(payload.encode("ascii")).decode("utf-8")
    return text


@cache
def _win32_cred_types():
    from ctypes import wintypes

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    p_cred = ctypes.POINTER(CREDENTIALW)
    advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(p_cred)]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredWriteW.argtypes = [p_cred, wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    return advapi32, CREDENTIALW, p_cred


def _read_win32_keyring() -> str | None:
    advapi32, _, p_cred_type = _win32_cred_types()
    p_cred = p_cred_type()
    if not advapi32.CredReadW(KEYRING_TARGET, 1, 0, ctypes.byref(p_cred)):
        return None
    try:
        cred = p_cred.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0 or not cred.CredentialBlob:
            return None
        raw_bytes = bytes(cred.CredentialBlob[:size])
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            text = raw_bytes.decode("utf-16-le", errors="replace")
        return text.rstrip("\x00") or None
    finally:
        advapi32.CredFree(p_cred)


def _write_win32_keyring(raw_json: str) -> bool:
    advapi32, CREDENTIALW, _ = _win32_cred_types()
    blob_bytes = raw_json.encode("utf-8")
    buf = (ctypes.c_ubyte * len(blob_bytes))(*blob_bytes)
    cred = CREDENTIALW()
    cred.Flags = 0
    cred.Type = 1  # CRED_TYPE_GENERIC
    cred.TargetName = KEYRING_TARGET
    cred.Comment = None
    cred.CredentialBlobSize = len(blob_bytes)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE
    cred.AttributeCount = 0
    cred.Attributes = None
    cred.TargetAlias = None
    cred.UserName = KEYRING_USER
    return bool(advapi32.CredWriteW(ctypes.byref(cred), 0))


def _delete_win32_keyring() -> bool:
    advapi32, _, _ = _win32_cred_types()
    return bool(advapi32.CredDeleteW(KEYRING_TARGET, 1, 0))


def _read_darwin_keyring() -> str | None:
    try:
        proc = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", KEYRING_SERVICE, "-a", KEYRING_USER, "-w"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return _decode_macos_secret(proc.stdout)
    except Exception:
        return None


def _write_darwin_keyring(raw_json: str) -> bool:
    encoded = _encode_macos_secret(raw_json)
    cmd_line = (
        f"add-generic-password -U -s {_quoted(KEYRING_SERVICE)} "
        f"-a {_quoted(KEYRING_USER)} -w {_quoted(encoded)}\n"
    )
    try:
        proc = subprocess.run(
            ["/usr/bin/security", "-i"],
            input=cmd_line,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _delete_darwin_keyring() -> bool:
    try:
        proc = subprocess.run(
            ["/usr/bin/security", "delete-generic-password", "-s", KEYRING_SERVICE, "-a", KEYRING_USER],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _read_linux_keyring() -> str | None:
    try:
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", KEYRING_SERVICE, "username", KEYRING_USER],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return proc.stdout.strip()


def _write_linux_keyring(raw_json: str) -> bool:
    try:
        proc = subprocess.run(
            [
                "secret-tool",
                "store",
                f"--label={KEYRING_TARGET}",
                "service",
                KEYRING_SERVICE,
                "username",
                KEYRING_USER,
            ],
            input=raw_json,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _delete_linux_keyring() -> bool:
    try:
        proc = subprocess.run(
            ["secret-tool", "clear", "service", KEYRING_SERVICE, "username", KEYRING_USER],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def read_keyring_token() -> str | None:
    """Read the Antigravity OAuth JSON from the OS keyring if available."""
    try:
        if sys.platform == "win32":
            return _read_win32_keyring()
        if sys.platform == "darwin":
            return _read_darwin_keyring()
        if sys.platform.startswith("linux"):
            return _read_linux_keyring()
    except OSError:
        logger.debug("Antigravity OS keyring read failed")
    return None


def write_keyring_token(raw_json: str) -> bool:
    """Write the Antigravity OAuth JSON to the OS keyring."""
    try:
        if sys.platform == "win32":
            return _write_win32_keyring(raw_json)
        if sys.platform == "darwin":
            return _write_darwin_keyring(raw_json)
        if sys.platform.startswith("linux"):
            return _write_linux_keyring(raw_json)
    except OSError:
        logger.debug("Antigravity OS keyring write failed")
    return False


def delete_keyring_token() -> bool:
    """Remove the Antigravity OAuth JSON from the OS keyring."""
    try:
        if sys.platform == "win32":
            return _delete_win32_keyring()
        if sys.platform == "darwin":
            return _delete_darwin_keyring()
        if sys.platform.startswith("linux"):
            return _delete_linux_keyring()
    except OSError:
        logger.debug("Antigravity OS keyring delete failed")
    return False


def _read_file_token(home: Path | None = None) -> str | None:
    path = token_file_path(home)
    if not path.is_file():
        return None
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return content or None


def _write_file_token(raw_json: str, home: Path | None = None) -> Path:
    path = token_file_path(home)
    atomic_write_text(path, raw_json.rstrip("\n") + "\n", mode=0o600)
    return path


def read_live_token_raw(
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Read the live Antigravity OAuth token JSON string, or None."""
    if home is not None or is_force_file_storage(env):
        return _read_file_token(home)
    from_keyring = read_keyring_token()
    if from_keyring:
        return from_keyring
    return _read_file_token(home)


def write_live_token_raw(
    raw_json: str,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Persist ``raw_json`` to the live Antigravity store and return backend used."""
    if home is not None or is_force_file_storage(env):
        _write_file_token(raw_json, home)
        return "file"
    if write_keyring_token(raw_json):
        path = token_file_path(home)
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass
        return "keyring"
    _write_file_token(raw_json, home)
    return "file"


def clear_live_token(
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Clear both the file fallback and (unless file-forced) OS keyring entry."""
    path = token_file_path(home)
    if path.exists():
        try:
            path.unlink()
        except OSError:
            pass
    if home is None and not is_force_file_storage(env):
        delete_keyring_token()
