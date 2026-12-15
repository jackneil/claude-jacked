"""Pace arrow, auto-swap pause hint and usage cache key for the Claude statusline.

Stdlib only, like the rest of the renderer (see jacked/statusline.py): it
runs on every Claude Code refresh, so nothing heavy is imported here.
"""

from __future__ import annotations

import math
import os

from jacked.statusline_common import DIM, RESET

PACE_UP = "↑"
# Below this share of a window, a linear projection is noise: two minutes
# into a 5-hour window, any usage at all "outpaces" the clock.
PACE_MIN_ELAPSED = 0.05
SWAP_PAUSED = f"{DIM}[swap paused]{RESET}"
USAGE_CACHE_BUCKET_SECONDS = 600


def _revision(path: str) -> "list | None":
    """[mtime_ns, size] of *path*, or None when it cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size]


def usage_source_signature(db_path: str, account: str, model_name: str, now: float) -> dict:
    """Revision key for the cached model usage segment and pause end.

    Stats the database rather than digesting it: jacked.db reaches tens of
    megabytes, and hashing it on every refresh would cost more than the query
    it saves. The database runs in WAL mode, so a jacked write lands in
    ``jacked.db-wal`` and leaves the main file alone until a checkpoint: the
    WAL's revision is part of the key, or a Resume would leave
    "[swap paused]" up until the clock bucket rolled. The account and the
    model are part of the key because switching either changes which number
    is correct, and the clock bucket keeps a cached segment from claiming to
    be fresh forever. Raises OSError when the database itself is missing.
    """
    st = os.stat(db_path)
    return {
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "device": st.st_dev,
        "inode": st.st_ino,
        "wal": _revision(db_path + "-wal"),
        "account": account,
        "model": model_name,
        "clock": int(now // USAGE_CACHE_BUCKET_SECONDS),
    }


def _number(value) -> "float | None":
    """A finite float, or None (bools, NaN, infinities and huge ints too)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def pace_arrow(used, resets_at, window_seconds: float, now: float) -> str:
    """Return "↑" when a window burns faster than its clock runs, else "".

    The arrow says: at the burn rate so far, this window reaches 100% before
    it resets (the used percent is above the elapsed share of the window). A
    window already at 100% gets none (its red 100% says it), and neither does
    a window too young for the projection to mean anything, or one whose
    reset is missing, passed or further away than the window is long.

    >>> pace_arrow(88.0, 3 * 86400, 7 * 86400, 0)    # 4/7 elapsed, 88% used
    '↑'
    >>> pace_arrow(7.0, 3600, 5 * 3600, 0)           # 80% elapsed, 7% used
    ''
    >>> pace_arrow(100.0, 3 * 86400, 7 * 86400, 0)   # already capped
    ''
    >>> pace_arrow(3.0, 5 * 3600 - 120, 5 * 3600, 0)  # two minutes in
    ''
    >>> pace_arrow(50.0, None, 5 * 3600, 0), pace_arrow(50.0, 9 * 86400, 7 * 86400, 0)
    ('', '')
    >>> pace_arrow(True, 3600, 5 * 3600, 0), pace_arrow(float("nan"), 3600, 5 * 3600, 0)
    ('', '')
    >>> pace_arrow(50.0, -10, 5 * 3600, 0), pace_arrow(10**400, 3600, 5 * 3600, 0)
    ('', '')
    """
    used = _number(used)
    resets_at = _number(resets_at)
    if used is None or resets_at is None:
        return ""
    remaining = resets_at - now
    if remaining <= 0 or remaining > window_seconds:
        return ""
    elapsed = 1.0 - remaining / window_seconds
    if elapsed < PACE_MIN_ELAPSED or used >= 100:
        return ""
    return PACE_UP if used / 100.0 > elapsed else ""


def swap_pause_until(raw_until, raw_enabled) -> "float | None":
    """Epoch seconds at which an auto-swap pause ends, or None for no pause.

    Mirrors the auto-swap tick (usage_monitor ``_read_tick_settings``):
    auto-swap must be on ("true", "1" or "yes", any case), and the stored
    time must parse and carry a time zone, because the tick ignores a naive
    one. The caller compares the result with the clock at each render, so a
    cached value never shows a pause that has already ended.

    >>> swap_pause_until("2026-12-15T18:00:00+00:00", "true")
    1797357600.0
    >>> swap_pause_until("2026-12-15T18:00:00Z", "YES")
    1797357600.0
    >>> swap_pause_until("2026-12-15T18:00:00", "true") is None   # naive: the tick ignores it
    True
    >>> swap_pause_until("2026-12-15T18:00:00Z", "false") is None
    True
    >>> swap_pause_until("", "true"), swap_pause_until(None, None), swap_pause_until("soon", "1")
    (None, None, None)
    """
    if not isinstance(raw_enabled, str) or raw_enabled.lower() not in ("true", "1", "yes"):
        return None
    if not isinstance(raw_until, str) or not raw_until:
        return None
    # Deferred: only a cache miss on the database path pays for datetime.
    import datetime

    try:
        ends = datetime.datetime.fromisoformat(raw_until.replace("Z", "+00:00"))
    except ValueError:
        return None
    if ends.tzinfo is None:
        return None
    try:
        return ends.timestamp()
    except (OSError, OverflowError, ValueError):
        return None
