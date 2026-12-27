"""Anomaly detectors for analytics data.

V1 detectors:
- cache_drop: session cache hit ratio much lower than 7-day average
- cost_outlier: session cost much higher than 7-day per-session average
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from jacked.web.analytics_db import AnalyticsDB

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------

CACHE_DROP_WARNING_RATIO = 0.70      # < 70% when avg is 90%+
CACHE_DROP_CRITICAL_RATIO = 0.30     # < 30% always critical
CACHE_DROP_AVG_MIN = 0.90            # 7-day avg must be 90%+ to fire warning
CACHE_DROP_MIN_MESSAGES = 10         # skip sessions with < 10 messages
CACHE_DROP_WARMUP_SKIP = 5           # exclude first N messages (cache warmup)

COST_OUTLIER_WARNING_MULT = 3.0      # > 3x average
COST_OUTLIER_CRITICAL_MULT = 6.0     # > 6x average
COST_OUTLIER_MIN_MESSAGES = 5        # skip sessions with < 5 messages
COST_OUTLIER_MIN_DURATION_MIN = 5    # skip sessions < 5 minutes

BASELINE_SECONDS = 600.0             # the 7-day baselines are kept this long

SESSION_LIVE_FOR = timedelta(hours=1)  # a quiet session holds a flag this long


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_snoozed(db: AnalyticsDB, flag_type: str) -> bool:
    """Check if a flag type is currently snoozed."""
    snooze_until = db.get_setting(f"snooze_{flag_type}_until")
    if snooze_until is None:
        return False
    try:
        snooze_dt = datetime.fromisoformat(snooze_until)
        if snooze_dt.tzinfo is None:
            snooze_dt = snooze_dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) < snooze_dt
    except (ValueError, TypeError):
        return False


def _has_active_flag(db: AnalyticsDB, session_id: str, flag_type: str) -> bool:
    """Check if an active (unresolved) flag already exists for this session+type."""
    for f in db.get_active_flags():
        if f["session_id"] == session_id and f["flag_type"] == flag_type:
            return True
    return False


def live_session_ids(db: AnalyticsDB) -> set[str]:
    """The sessions with a message in the last hour.

    An open flag belongs to one of these. ``detect_anomalies`` raises flags
    for them only, and ``auto_resolve_flags`` resolves the flags of all other
    sessions. Both sides must use this one rule: when the detectors had no
    such rule, each service start raised a flag for each finished session in
    the history and resolved it in the same pass (#420).
    """
    cutoff = (datetime.now(timezone.utc) - SESSION_LIVE_FOR).isoformat()
    with db._reader() as conn:
        rows = conn.execute(
            "SELECT DISTINCT session_id FROM messages INDEXED BY idx_messages_ts "
            "WHERE timestamp >= ?",
            (cutoff,),
        ).fetchall()
    return {r["session_id"] for r in rows}


# ---------------------------------------------------------------------------
# 7-day baselines
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Baselines:
    """What the last 7 days look like: the detectors compare a session to this."""

    #: Cache hit ratio over all messages, or None when no tokens were used.
    cache_ratio: float | None
    #: Cost of each session with COST_OUTLIER_MIN_MESSAGES messages or more.
    session_costs: dict[str, float]

    def average_cost(self, excluding: set[str]) -> float | None:
        """The average session cost, without the sessions in *excluding*.

        >>> week = Baselines(cache_ratio=None, session_costs={"a": 1.0, "b": 3.0, "c": 50.0})
        >>> week.average_cost(excluding={"c"})
        2.0
        >>> week.average_cost(excluding={"a", "b", "c"}) is None
        True
        """
        costs = [cost for sid, cost in self.session_costs.items() if sid not in excluding]
        return sum(costs) / len(costs) if costs else None


def compute_baselines(db: AnalyticsDB) -> Baselines:
    """Read the 7-day baselines from the messages table.

    Both queries name the timestamp index, for the reason that
    ``AnalyticsDB.get_session_list`` gives.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    with db._reader() as conn:
        tokens = conn.execute(
            "SELECT "
            "  COALESCE(SUM(cache_read_tokens), 0) AS cache_read, "
            "  COALESCE(SUM(input_tokens), 0) + COALESCE(SUM(cache_create_tokens), 0) AS uncached "
            "FROM messages INDEXED BY idx_messages_ts WHERE timestamp >= ?",
            (cutoff,),
        ).fetchone()
        costs = conn.execute(
            "SELECT session_id, SUM(estimated_cost_usd) AS cost "
            "FROM messages INDEXED BY idx_messages_ts WHERE timestamp >= ? "
            "GROUP BY session_id HAVING COUNT(*) >= ? AND cost IS NOT NULL",
            (cutoff, COST_OUTLIER_MIN_MESSAGES),
        ).fetchall()
    total = tokens["cache_read"] + tokens["uncached"]
    return Baselines(
        cache_ratio=tokens["cache_read"] / total if total else None,
        session_costs={row["session_id"]: row["cost"] for row in costs},
    )


class BaselineCache:
    """Keeps the baselines in memory, and reads them again after BASELINE_SECONDS.

    The live monitor runs a pass each second while a session works. Seven days
    of messages do not change in a second, and to read them costs far more than
    the rest of the pass. *clock* gives a time in seconds; a test replaces it.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._computed_at = 0.0
        self._baselines: Baselines | None = None

    def get(self, db: AnalyticsDB) -> Baselines:
        """The baselines of *db*, at most BASELINE_SECONDS old."""
        now = self._clock()
        if self._baselines is None or abs(now - self._computed_at) >= BASELINE_SECONDS:
            self._baselines = compute_baselines(db)
            self._computed_at = now
        return self._baselines


# ---------------------------------------------------------------------------
# cache_drop detector
# ---------------------------------------------------------------------------

def _detect_cache_drop(db: AnalyticsDB, session_ids: list[str], week: Baselines) -> list[dict]:
    """Detect sessions with abnormally low cache hit rates.

    Cache hit ratio = cache_read / (cache_read + input + cache_create)
    Compares session ratio (excluding first 5 warmup messages) against
    the 7-day average in *week*. Only fires for sessions with 10+ messages.
    """
    if _is_snoozed(db, "cache_drop"):
        return []

    avg_ratio = week.cache_ratio
    if avg_ratio is None:
        return []
    flags = []

    placeholders = ",".join("?" for _ in session_ids)
    with db._reader() as conn:
        sessions = conn.execute(
            f"SELECT session_id, project_hash, COUNT(*) AS msg_count "
            f"FROM messages WHERE session_id IN ({placeholders}) "
            f"GROUP BY session_id HAVING msg_count >= ?",
            [*session_ids, CACHE_DROP_MIN_MESSAGES],
        ).fetchall()

    for s in sessions:
        sid = s["session_id"]
        if _has_active_flag(db, sid, "cache_drop"):
            continue

        # Get messages for this session, ordered by timestamp, skip first 5
        with db._reader() as conn:
            rows = conn.execute(
                "SELECT cache_read_tokens, input_tokens, cache_create_tokens "
                "FROM messages WHERE session_id = ? ORDER BY timestamp "
                f"LIMIT -1 OFFSET {CACHE_DROP_WARMUP_SKIP}",
                (sid,),
            ).fetchall()

        if not rows:
            continue

        total_read = sum(r["cache_read_tokens"] for r in rows)
        total_input = sum(r["input_tokens"] for r in rows)
        total_create = sum(r["cache_create_tokens"] for r in rows)
        denom = total_read + total_input + total_create
        if denom == 0:
            continue

        session_ratio = total_read / denom

        # Determine severity
        severity = None
        if session_ratio < CACHE_DROP_CRITICAL_RATIO:
            severity = "critical"
        elif session_ratio < CACHE_DROP_WARNING_RATIO and avg_ratio >= CACHE_DROP_AVG_MIN:
            severity = "warning"

        if severity:
            flags.append({
                "flag_type": "cache_drop",
                "severity": severity,
                "session_id": sid,
                "project_hash": s["project_hash"],
                "message": (
                    f"Cache hit ratio {session_ratio:.0%} "
                    f"(7-day avg {avg_ratio:.0%})"
                ),
            })

    return flags


# ---------------------------------------------------------------------------
# cost_outlier detector
# ---------------------------------------------------------------------------

def _detect_cost_outlier(db: AnalyticsDB, session_ids: list[str], week: Baselines) -> list[dict]:
    """Detect sessions with abnormally high cost.

    Compares session total cost against the 7-day average of the other sessions.
    Only fires for sessions with 5+ messages and 5+ minute duration.
    """
    if _is_snoozed(db, "cost_outlier"):
        return []

    flags = []

    placeholders = ",".join("?" for _ in session_ids)
    with db._reader() as conn:
        sessions = conn.execute(
            f"SELECT session_id, project_hash, "
            f"  COUNT(*) AS msg_count, "
            f"  SUM(COALESCE(cost_usd, estimated_cost_usd)) AS total_cost, "
            f"  MIN(timestamp) AS first_ts, "
            f"  MAX(timestamp) AS last_ts "
            f"FROM messages WHERE session_id IN ({placeholders}) "
            f"GROUP BY session_id HAVING msg_count >= ?",
            [*session_ids, COST_OUTLIER_MIN_MESSAGES],
        ).fetchall()

    for s in sessions:
        sid = s["session_id"]
        if _has_active_flag(db, sid, "cost_outlier"):
            continue

        # Check minimum duration (5 minutes)
        try:
            first_dt = datetime.fromisoformat(s["first_ts"])
            last_dt = datetime.fromisoformat(s["last_ts"])
            duration_min = (last_dt - first_dt).total_seconds() / 60.0
        except (ValueError, TypeError):
            continue

        if duration_min < COST_OUTLIER_MIN_DURATION_MIN:
            continue

        # Only this session is left out, so the result does not depend on
        # which other sessions share the pass.
        avg_cost = week.average_cost(excluding={sid})
        if not avg_cost:
            continue

        total_cost = s["total_cost"]
        multiplier = total_cost / avg_cost

        severity = None
        if multiplier >= COST_OUTLIER_CRITICAL_MULT:
            severity = "critical"
        elif multiplier >= COST_OUTLIER_WARNING_MULT:
            severity = "warning"

        if severity:
            flags.append({
                "flag_type": "cost_outlier",
                "severity": severity,
                "session_id": sid,
                "project_hash": s["project_hash"],
                "message": (
                    f"Session cost ${total_cost:.2f} is "
                    f"{multiplier:.1f}x the 7-day avg ${avg_cost:.2f}"
                ),
            })

    return flags


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

def detect_anomalies(
    db: AnalyticsDB,
    session_ids: list[str] | None = None,
    baselines: BaselineCache | None = None,
) -> list[dict]:
    """Run all v1 detectors on live sessions. Return the flags raised.

    *session_ids* limits the pass to these sessions. A session that is not
    live gets no flag (see ``live_session_ids``). A caller that runs many
    passes gives its *baselines*, so they do not read 7 days of messages each.
    """
    live = live_session_ids(db)
    candidate_ids = sorted(live if session_ids is None else live.intersection(session_ids))
    if not candidate_ids:
        return []
    week = (baselines or BaselineCache()).get(db)

    detectors = [
        _detect_cache_drop,
        _detect_cost_outlier,
    ]

    new_flags = []
    for detector in detectors:
        try:
            candidates = detector(db, candidate_ids, week)
        except Exception:
            logger.exception("Anomaly detector %s failed", detector.__name__)
            continue

        for flag in candidates:
            try:
                db.upsert_flag(
                    flag_type=flag["flag_type"],
                    severity=flag["severity"],
                    session_id=flag["session_id"],
                    project_hash=flag["project_hash"],
                    message=flag["message"],
                )
                new_flags.append(flag)
            except Exception:
                logger.exception("Failed to store flag %s", flag)

    return new_flags


# ---------------------------------------------------------------------------
# Auto-resolve
# ---------------------------------------------------------------------------

def auto_resolve_flags(db: AnalyticsDB) -> None:
    """Resolve the flags of the sessions that are not live any more."""
    active = [flag for flag in db.get_active_flags() if flag["session_id"]]
    if not active:
        return
    live = live_session_ids(db)
    for flag in active:
        if flag["session_id"] not in live:
            db.resolve_flag(flag["id"])
