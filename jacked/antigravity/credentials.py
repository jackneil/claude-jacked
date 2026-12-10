"""Token parsing, normalization, fingerprinting, and per-slot snapshot files."""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jacked.antigravity.store import antigravity_cli_dir
from jacked.atomic_io import atomic_write_text

_DEFAULT_TOKEN_PLACEHOLDER = "antigravity-oauth"


def _decode_jwt_payload(jwt_token: str) -> dict[str, Any]:
    parts = (jwt_token or "").split(".")
    if len(parts) < 2:
        return {}
    segment = parts[1]
    padded = segment + "=" * (-len(segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        obj = json.loads(decoded.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def parse_token_json(raw: str) -> dict[str, Any]:
    """Parse raw Antigravity token JSON and ensure it carries OAuth token fields."""
    if not raw or not raw.strip():
        raise ValueError("Empty Antigravity token payload")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Antigravity token payload must be a JSON object")
    inner = data.get("token") if isinstance(data.get("token"), dict) else data
    has_creds = any(
        isinstance(inner.get(k), str) and inner.get(k).strip()
        for k in ("access_token", "refresh_token", "id_token")
    )
    if not has_creds:
        raise ValueError("Antigravity token JSON is missing access_token / refresh_token")
    return data


def _parse_expiry_epoch(value: Any) -> int:
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            return int(time.time()) + 3600
    return int(time.time()) + 3600


def extract_token_fields(raw: str) -> dict[str, Any]:
    """Extract normalized account fields from raw Antigravity OAuth JSON."""
    data = parse_token_json(raw)
    inner = data.get("token") if isinstance(data.get("token"), dict) else data

    access_token = str(inner.get("access_token") or _DEFAULT_TOKEN_PLACEHOLDER)
    refresh_token = inner.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token.strip():
        refresh_token = None

    email_raw = (
        data.get("email")
        or data.get("id_token_email")
        or inner.get("email")
        or inner.get("id_token_email")
        or _decode_jwt_payload(str(inner.get("id_token") or data.get("id_token") or "")).get("email")
    )
    email = str(email_raw).strip().lower() if isinstance(email_raw, str) and email_raw.strip() else None

    expiry_raw = (
        inner.get("expiry")
        or inner.get("expires_at")
        or data.get("expiry")
        or data.get("expires_at")
    )
    expires_at = _parse_expiry_epoch(expiry_raw)

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": expires_at,
        "email": email,
        "raw_dict": data,
    }


def token_fingerprint(raw: str | None) -> str | None:
    """Return a stable 16-hex fingerprint for an Antigravity OAuth token JSON.

    Hashes the durable ``refresh_token`` (or ``id_token`` / ``access_token``
    fallback) plus normalized ``email`` so silent access-token refreshes by
    ``agy`` keep the same account fingerprint while swaps change it.
    """
    if not raw or not raw.strip():
        return None
    try:
        fields = extract_token_fields(raw)
    except ValueError:
        return None
    material = fields["refresh_token"] or fields["raw_dict"].get("id_token") or fields["access_token"]
    identity = f"{fields['email'] or ''}|{material}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def slots_dir(root: Path | None = None) -> Path:
    """Return ``<antigravity-cli-dir>/jacked-accounts``."""
    base = Path(root) if root is not None else antigravity_cli_dir()
    return base / "jacked-accounts"


def slot_token_path(slot_id: int, root: Path | None = None) -> Path:
    """Return the per-slot Antigravity OAuth snapshot file path."""
    return slots_dir(root) / str(int(slot_id)) / "antigravity-oauth-token"


def save_slot_token(slot_id: int, raw_json: str, root: Path | None = None) -> Path:
    """Losslessly snapshot ``raw_json`` into the slot directory (0600)."""
    parse_token_json(raw_json)
    path = slot_token_path(slot_id, root)
    atomic_write_text(path, raw_json.rstrip("\n") + "\n", mode=0o600)
    return path


def load_slot_token(slot_id: int, root: Path | None = None) -> str | None:
    """Load the lossless token JSON saved for ``slot_id``, or None."""
    path = slot_token_path(slot_id, root)
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return raw or None


def remove_slot_token(slot_id: int, root: Path | None = None) -> None:
    """Delete the per-slot credential directory if it exists."""
    slot_dir = slots_dir(root) / str(int(slot_id))
    if slot_dir.exists():
        shutil.rmtree(slot_dir, ignore_errors=True)
