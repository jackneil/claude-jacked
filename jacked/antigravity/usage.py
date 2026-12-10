"""Usage fetching and normalization via ``agy usage --json``."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from typing import Any

from jacked.antigravity.accounts import live_antigravity_account_id
from jacked.antigravity.credentials import token_fingerprint
from jacked.antigravity.store import read_live_token_raw
from jacked.findbin import build_cli_env, cli_exec_argv, find_bin
from jacked.providers import ANTIGRAVITY, provider_of
from jacked.winproc import NO_WINDOW

logger = logging.getLogger("jacked.antigravity.usage")

_FIVE_HOUR_KEYS = frozenset({"5h", "five_hour", "5_hour"})
_WEEKLY_KEYS = frozenset({"weekly", "7d", "seven_day", "7_day"})


def _bucket_to_window(bucket: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(bucket, dict):
        return None
    rem_raw = bucket.get("remaining_fraction")
    if rem_raw is None:
        return None
    try:
        rem = float(rem_raw)
    except (TypeError, ValueError):
        return None
    utilization = round(max(0.0, min(100.0, (1.0 - rem) * 100.0)), 2)
    out: dict[str, Any] = {
        "utilization": utilization,
        "remaining_fraction": rem,
    }
    reset_time = bucket.get("reset_time") or bucket.get("resets_at")
    if isinstance(reset_time, str) and reset_time.strip():
        out["resets_at"] = reset_time.strip()
    return out


def _extract_group_windows(group: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    five: dict[str, Any] | None = None
    seven: dict[str, Any] | None = None
    buckets = group.get("buckets") or []
    if not isinstance(buckets, list):
        return {"five_hour": None, "seven_day": None}
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        win_key = str(bucket.get("window") or "").strip().lower()
        converted = _bucket_to_window(bucket)
        if converted is None:
            continue
        if win_key in _FIVE_HOUR_KEYS and five is None:
            five = converted
        elif win_key in _WEEKLY_KEYS and seven is None:
            seven = converted
    return {"five_hour": five, "seven_day": seven}


def _short_group_label(name: str) -> str:
    low = name.strip().lower()
    if "claude" in low and "gpt" in low:
        return "Claude & GPT"
    if "gemini" in low:
        return "Gemini"
    return name.strip() or "Model"


def normalize_antigravity_usage(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize ``agy usage --json`` output into jacked's cached-usage structure."""
    if not isinstance(payload, dict):
        raise ValueError("Usage payload must be a JSON object")

    status = str(payload.get("status") or "").strip().upper()
    if status and status != "SUCCESS":
        raise ValueError(f"Antigravity usage returned status {status}")

    groups_raw = ((payload.get("command") or {}).get("data") or {}).get("groups")
    if groups_raw is None:
        groups_raw = payload.get("groups")
    if not isinstance(groups_raw, list) or not groups_raw:
        raise ValueError("Antigravity usage payload has no quota groups")

    primary_idx = 0
    for idx, grp in enumerate(groups_raw):
        name = str((grp or {}).get("name") or "").lower()
        if "gemini" in name:
            primary_idx = idx
            break

    normalized_groups: list[dict[str, Any]] = []
    additional_rate_limits: list[dict[str, Any]] = []

    for idx, grp in enumerate(groups_raw):
        if not isinstance(grp, dict):
            continue
        name = str(grp.get("name") or f"Group {idx + 1}").strip()
        windows = _extract_group_windows(grp)
        entry = {
            "name": name,
            "label": _short_group_label(name),
            "five_hour": windows["five_hour"],
            "seven_day": windows["seven_day"],
        }
        normalized_groups.append(entry)
        if idx != primary_idx:
            additional_rate_limits.append(
                {
                    "limit_name": entry["label"],
                    "raw_name": name,
                    "rate_limit": {
                        "primary_window": windows["five_hour"],
                        "secondary_window": windows["seven_day"],
                    },
                }
            )

    primary = normalized_groups[primary_idx] if normalized_groups else {"five_hour": None, "seven_day": None}
    five = primary["five_hour"]
    seven = primary["seven_day"]

    raw_doc: dict[str, Any] = {
        "source": "agy_usage",
        "groups": normalized_groups,
        "additional_rate_limits": additional_rate_limits,
        "reported": {
            "five_hour": five is not None,
            "seven_day": seven is not None,
        },
    }
    if five is not None:
        raw_doc["five_hour"] = five
    if seven is not None:
        raw_doc["seven_day"] = seven

    return {
        "five_hour": five,
        "seven_day": seven,
        "five_hour_resets_at": five.get("resets_at") if five else None,
        "seven_day_resets_at": seven.get("resets_at") if seven else None,
        "raw": raw_doc,
    }


def _run_agy_usage(agy_bin: str, timeout: float) -> dict[str, Any]:
    proc = subprocess.run(
        cli_exec_argv(agy_bin, "usage", "--json"),
        env=build_cli_env(agy_bin),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        creationflags=NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"agy usage exited {proc.returncode}")
    return json.loads(proc.stdout)


async def fetch_antigravity_usage(
    account_id: int,
    db,
    *,
    state=None,
    timeout: float = 20.0,
) -> dict[str, Any] | None:
    """Fetch live usage for the active Antigravity account with TOCTOU guard."""
    acct = await asyncio.to_thread(db.get_account, account_id)
    if not acct or provider_of(acct) != ANTIGRAVITY:
        return None
    if await asyncio.to_thread(live_antigravity_account_id, db) != int(account_id):
        return {"_cached": True}

    agy_bin = await asyncio.to_thread(find_bin, "agy")
    if not agy_bin:
        return None

    before_fp = await asyncio.to_thread(lambda: token_fingerprint(read_live_token_raw()))
    try:
        payload = await asyncio.to_thread(_run_agy_usage, agy_bin, timeout)
        normalized = normalize_antigravity_usage(payload)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError, RuntimeError):
        logger.warning("Failed to fetch Antigravity usage for account %s", account_id)
        return None

    after_fp = await asyncio.to_thread(lambda: token_fingerprint(read_live_token_raw()))
    live_after = await asyncio.to_thread(live_antigravity_account_id, db)
    if live_after != int(account_id) or (before_fp and after_fp and before_fp != after_fp):
        logger.info("Discarding Antigravity usage read for %s due to concurrent account switch", account_id)
        return None

    five = normalized["five_hour"]
    seven = normalized["seven_day"]
    await asyncio.to_thread(
        db.update_account_usage_cache,
        account_id,
        five_hour=five["utilization"] if five else None,
        seven_day=seven["utilization"] if seven else None,
        five_hour_resets_at=normalized["five_hour_resets_at"],
        seven_day_resets_at=normalized["seven_day_resets_at"],
        clear_five_hour=five is None,
        clear_seven_day=seven is None,
        raw=normalized["raw"],
    )
    return {
        "five_hour": five,
        "seven_day": seven,
    }
