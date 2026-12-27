"""Unit tests for jacked.web.analytics_anomalies — anomaly detectors.

Covers: cache_drop and cost_outlier detectors, detect_anomalies orchestrator,
auto_resolve_flags, and the two together in one pass.
"""

from datetime import datetime, timedelta, timezone


from jacked.web.analytics_db import AnalyticsDB
from jacked.web.analytics_anomalies import (
    detect_anomalies,
    auto_resolve_flags,
    compute_baselines,
    live_session_ids,
    _detect_cache_drop,
    _detect_cost_outlier,
)
from jacked.web.analytics_monitor import _run_anomaly_pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_db():
    return AnalyticsDB(db_path=":memory:")


def _ts(hours_ago=0, days_ago=0):
    dt = datetime.now(timezone.utc) - timedelta(days=days_ago, hours=hours_ago)
    return dt.isoformat()


def _insert_session(db, session_id, project_hash, messages, started_ago=timedelta(hours=2)):
    """Helper: insert a batch of messages for a session.

    Timestamps are relative to now (1 minute apart, starting 2 hours ago)
    so they stay inside the detectors' 7-day rolling window and sessions
    with 6+ messages clear the 5-minute duration gate. A session of the
    default start is finished; pass a shorter *started_ago* for a live one.
    """
    base = datetime.now(timezone.utc) - started_ago
    db.insert_messages([{
        "id": f"{session_id}_{i}",
        "session_id": session_id,
        "project_hash": project_hash,
        "timestamp": (base + timedelta(minutes=i)).isoformat(),
        "model": m.get("model", "claude-opus-4-6"),
        "input_tokens": m.get("input", 100),
        "output_tokens": m.get("output", 500),
        "cache_read_tokens": m.get("cache_read", 50000),
        "cache_create_tokens": m.get("cache_create", 1000),
        "estimated_cost_usd": m.get("cost", 0.05),
        "is_subagent": m.get("is_subagent", False),
    } for i, m in enumerate(messages)])


def _seed_normal_sessions(db, count=5):
    """Insert several 'normal' sessions with high cache rates and moderate cost."""
    for s in range(count):
        msgs = []
        for i in range(15):
            msgs.append({
                "cache_read": 50000,
                "cache_create": 1000,
                "input": 100,
                "cost": 0.05,
            })
        _insert_session(db, f"normal_{s}", "proj1", msgs)


# ---------------------------------------------------------------------------
# cache_drop detector
# ---------------------------------------------------------------------------

class TestCacheDropDetector:
    def test_detects_low_cache_session(self):
        """Session with ~17% cache rate should trigger warning when avg is ~98%."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        # Bad session: low cache hit ratio (~17%)
        bad_msgs = []
        for i in range(12):
            bad_msgs.append({
                "cache_read": 1000,       # very low
                "cache_create": 1000,
                "input": 4000,            # high input relative to cache
                "cost": 0.10,
            })
        _insert_session(db, "bad_cache", "proj1", bad_msgs)

        flags = _detect_cache_drop(db, ["bad_cache"], compute_baselines(db))
        assert len(flags) == 1
        assert flags[0]["flag_type"] == "cache_drop"
        assert flags[0]["session_id"] == "bad_cache"
        assert flags[0]["severity"] in ("warning", "critical")
        db.close()

    def test_critical_severity_for_very_low_cache(self):
        """Session with < 30% cache should be critical."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        bad_msgs = []
        for i in range(12):
            bad_msgs.append({
                "cache_read": 500,
                "cache_create": 1000,
                "input": 8000,
                "cost": 0.10,
            })
        _insert_session(db, "terrible_cache", "proj1", bad_msgs)

        flags = _detect_cache_drop(db, ["terrible_cache"], compute_baselines(db))
        assert len(flags) == 1
        assert flags[0]["severity"] == "critical"
        db.close()

    def test_excludes_first_5_messages(self):
        """First 5 messages (warmup) should be excluded from cache analysis."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        # Session where first 5 msgs have terrible cache, rest are fine
        msgs = []
        for i in range(12):
            if i < 5:
                msgs.append({
                    "cache_read": 0,
                    "cache_create": 5000,
                    "input": 5000,
                    "cost": 0.10,
                })
            else:
                msgs.append({
                    "cache_read": 50000,
                    "cache_create": 1000,
                    "input": 100,
                    "cost": 0.05,
                })
        _insert_session(db, "warmup_session", "proj1", msgs)

        flags = _detect_cache_drop(db, ["warmup_session"], compute_baselines(db))
        # After excluding first 5, cache is great -- no flag
        assert len(flags) == 0
        db.close()

    def test_skips_sessions_under_10_messages(self):
        """Sessions with fewer than 10 messages should not trigger cache_drop."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        # Only 8 messages -- below threshold
        bad_msgs = []
        for i in range(8):
            bad_msgs.append({
                "cache_read": 100,
                "cache_create": 1000,
                "input": 5000,
                "cost": 0.10,
            })
        _insert_session(db, "short_session", "proj1", bad_msgs)

        flags = _detect_cache_drop(db, ["short_session"], compute_baselines(db))
        assert len(flags) == 0
        db.close()

    def test_no_flag_for_good_cache(self):
        """Session with 95%+ cache should not trigger."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        good_msgs = []
        for i in range(12):
            good_msgs.append({
                "cache_read": 50000,
                "cache_create": 500,
                "input": 100,
                "cost": 0.05,
            })
        _insert_session(db, "good_cache", "proj1", good_msgs)

        flags = _detect_cache_drop(db, ["good_cache"], compute_baselines(db))
        assert len(flags) == 0
        db.close()


# ---------------------------------------------------------------------------
# cost_outlier detector
# ---------------------------------------------------------------------------

class TestCostOutlierDetector:
    def test_detects_expensive_session(self):
        """Session ~4x the average cost should trigger warning."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        # Normal sessions = 15 msgs x $0.05 = $0.75 avg
        # This session = 10 x $0.15 = $1.50 -> but need 5+ min duration
        # Actually need > 3x: 10 msgs x $0.30 = $3.00 -> $3.00/$0.75 = 4x -> warning
        expensive_msgs = []
        for i in range(10):
            expensive_msgs.append({"cost": 0.30})
        _insert_session(db, "expensive", "proj1", expensive_msgs)

        flags = _detect_cost_outlier(db, ["expensive"], compute_baselines(db))
        assert len(flags) == 1
        assert flags[0]["flag_type"] == "cost_outlier"
        assert flags[0]["session_id"] == "expensive"
        assert flags[0]["severity"] == "warning"
        db.close()

    def test_critical_severity_for_very_expensive(self):
        """Session 8x+ average should be critical."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        expensive_msgs = []
        for i in range(10):
            expensive_msgs.append({"cost": 5.00})  # 100x per-message cost
        _insert_session(db, "very_expensive", "proj1", expensive_msgs)

        flags = _detect_cost_outlier(db, ["very_expensive"], compute_baselines(db))
        assert len(flags) == 1
        assert flags[0]["severity"] == "critical"
        db.close()

    def test_skips_sessions_under_5_messages(self):
        """Sessions with fewer than 5 messages should not trigger."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        short_msgs = []
        for i in range(4):
            short_msgs.append({"cost": 5.00})
        _insert_session(db, "short_expensive", "proj1", short_msgs)

        flags = _detect_cost_outlier(db, ["short_expensive"], compute_baselines(db))
        assert len(flags) == 0
        db.close()

    def test_skips_sessions_under_5_minutes(self):
        """Sessions shorter than 5 minutes should not trigger."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        # 6 messages but all within 2 minutes
        now = datetime.now(timezone.utc)
        db.insert_messages([{
            "id": f"quick_{i}",
            "session_id": "quick_session",
            "project_hash": "proj1",
            "timestamp": (now - timedelta(seconds=30 * i)).isoformat(),
            "model": "claude-opus-4-6",
            "input_tokens": 100,
            "output_tokens": 500,
            "cache_read_tokens": 50000,
            "cache_create_tokens": 1000,
            "estimated_cost_usd": 5.00,
            "is_subagent": 0,
        } for i in range(6)])

        flags = _detect_cost_outlier(db, ["quick_session"], compute_baselines(db))
        assert len(flags) == 0
        db.close()

    def test_severity_does_not_depend_on_the_other_sessions_of_the_pass(self):
        """The average left out every session of the pass, so one session was a
        warning alone and critical in a pass with nine others."""
        db = _make_db()
        for number in range(30):
            _insert_session(db, f"usual_{number}", "proj1", [{"cost": 0.20}] * 10)
        busy = [f"busy_{number}" for number in range(10)]
        for session_id in busy:
            _insert_session(db, session_id, "proj1", [{"cost": 2.00}] * 10)
        week = compute_baselines(db)

        alone = _detect_cost_outlier(db, busy[:1], week)
        together = _detect_cost_outlier(db, busy, week)

        assert [flag["severity"] for flag in alone] == ["warning"]
        assert [flag for flag in together if flag["session_id"] == busy[0]] == alone
        db.close()

    def test_no_flag_for_normal_cost(self):
        """Session at normal cost should not trigger."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)

        normal_msgs = []
        for i in range(10):
            normal_msgs.append({"cost": 0.05})
        _insert_session(db, "normal_cost", "proj1", normal_msgs)

        flags = _detect_cost_outlier(db, ["normal_cost"], compute_baselines(db))
        assert len(flags) == 0
        db.close()


# ---------------------------------------------------------------------------
# detect_anomalies orchestrator
# ---------------------------------------------------------------------------

def _insert_expensive_session(db, session_id, started_ago):
    """A session that costs more than 6x the average of the normal sessions."""
    _insert_session(db, session_id, "proj1", [{"cost": 5.00} for _ in range(10)], started_ago)


class TestDetectAnomalies:
    def test_orchestrator_inserts_flags(self):
        """detect_anomalies should insert flags into the DB and return them."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)
        _insert_expensive_session(db, "boom", timedelta(minutes=30))

        new_flags = detect_anomalies(db, session_ids=["boom"])
        assert len(new_flags) >= 1

        # Verify flags actually in DB
        active = db.get_active_flags()
        assert any(f["session_id"] == "boom" for f in active)
        db.close()

    def test_orchestrator_skips_existing_flags(self):
        """Flags should not be duplicated for the same session+type."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)
        _insert_expensive_session(db, "boom", timedelta(minutes=30))

        # First run
        detect_anomalies(db, session_ids=["boom"])
        # Second run -- should skip existing
        second = detect_anomalies(db, session_ids=["boom"])
        assert len(second) == 0

        # Only one set of flags in DB
        active = db.get_active_flags()
        cost_flags = [f for f in active if f["session_id"] == "boom"
                      and f["flag_type"] == "cost_outlier"]
        assert len(cost_flags) == 1
        db.close()

    def test_orchestrator_respects_snooze(self):
        """Snoozed flag types should not fire."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)
        _insert_expensive_session(db, "boom", timedelta(minutes=30))

        # Snooze cost_outlier until far future
        future = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
        db.set_setting("snooze_cost_outlier_until", future)

        flags = detect_anomalies(db, session_ids=["boom"])
        cost_flags = [f for f in flags if f["flag_type"] == "cost_outlier"]
        assert len(cost_flags) == 0
        db.close()

    def test_a_full_pass_writes_no_flag_for_a_finished_session(self):
        """Each service start wrote one row for each finished session over a
        threshold, and the resolve step of the same pass closed it (#420)."""
        db = _make_db()
        _seed_normal_sessions(db, count=5)
        _insert_expensive_session(db, "finished", timedelta(hours=30))
        _insert_expensive_session(db, "live", timedelta(minutes=30))

        raised = _run_anomaly_pass(db)

        with db._reader() as conn:
            rows = conn.execute("SELECT session_id, resolved_at FROM flags").fetchall()
        assert [f["session_id"] for f in raised] == ["live"]
        assert [tuple(r) for r in rows] == [("live", None)]
        db.close()


def test_no_query_of_a_pass_scans_a_whole_table():
    """Without its index hint the cost average read every message ever stored
    (#389), and without idx_flags_session each flag write reads every flag row.
    The answers stay right, so no other test sees either one."""
    db = _make_db()
    conn = db._get_connection()
    statements = []
    conn.set_trace_callback(statements.append)
    compute_baselines(db)
    live_session_ids(db)
    db.upsert_flag("cost_outlier", "warning", "s1", "p1", "4x")
    db.upsert_flag("cost_outlier", "critical", "s1", "p1", "8x")
    conn.set_trace_callback(None)

    queries = [sql for sql in statements if sql.lstrip().startswith(("SELECT", "UPDATE"))]
    steps = [row["detail"] for sql in queries for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}")]

    assert len(queries) == 6
    assert [step for step in steps if step.startswith("SCAN")] == []
    db.close()


# ---------------------------------------------------------------------------
# auto_resolve_flags
# ---------------------------------------------------------------------------

class TestAutoResolveFlags:
    def test_resolves_stale_session(self):
        """Flags for sessions with no recent messages should be resolved."""
        db = _make_db()

        # Insert a message from 2 hours ago
        db.insert_messages([{
            "id": "old_msg_1",
            "session_id": "stale_session",
            "project_hash": "proj1",
            "timestamp": _ts(hours_ago=2),
            "model": "claude-opus-4-6",
            "input_tokens": 100,
            "output_tokens": 500,
            "cache_read_tokens": 50000,
            "cache_create_tokens": 1000,
            "estimated_cost_usd": 0.05,
            "is_subagent": 0,
        }])
        db.upsert_flag("cost_outlier", "warning", "stale_session", "proj1",
                        "Session cost is 4x the average")

        auto_resolve_flags(db)

        active = db.get_active_flags()
        assert len(active) == 0
        db.close()

    def test_keeps_active_session_flags(self):
        """Flags for sessions with recent messages should NOT be resolved."""
        db = _make_db()

        # Insert a message from 10 minutes ago
        db.insert_messages([{
            "id": "recent_msg_1",
            "session_id": "active_session",
            "project_hash": "proj1",
            "timestamp": _ts(hours_ago=0),
            "model": "claude-opus-4-6",
            "input_tokens": 100,
            "output_tokens": 500,
            "cache_read_tokens": 50000,
            "cache_create_tokens": 1000,
            "estimated_cost_usd": 0.05,
            "is_subagent": 0,
        }])
        db.upsert_flag("cost_outlier", "warning", "active_session", "proj1",
                        "Session cost is 4x the average")

        auto_resolve_flags(db)

        active = db.get_active_flags()
        assert len(active) == 1
        assert active[0]["session_id"] == "active_session"
        db.close()
