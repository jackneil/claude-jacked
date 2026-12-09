"""The token-usage pages read only fields their endpoints actually send (#388).

The overview, sessions and trends components each read record fields by name.
When the names drifted from what AnalyticsDB returns, the pages rendered zeros,
a 1% cache rate and $0.00 with no error anywhere, because neither side's tests
looked at the other. These tests read the field names out of the JS and check
them against real AnalyticsDB output.
"""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jacked.web.analytics_db import AnalyticsDB

WEB = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web" / "js" / "components"


def _code(name: str) -> str:
    """A component's source with // line comments removed, so prose never counts as a read."""
    src = (WEB / name).read_text(encoding="utf-8")
    return re.sub(r"(?m)^\s*//.*$|\s//\s.*$", "", src)


def _fields(source: str, var: str, *, at_least: set[str]) -> set[str]:
    """Fields read as `<var>.<name>`. `at_least` must be among them, so renaming
    the loop variable fails here instead of leaving an empty set that passes."""
    found = {m.group(1) for m in re.finditer(rf"\b{var}\??\.([a-z_]+)\b", source)}
    assert at_least <= found, f"{var}: expected reads of {at_least - found}; did the variable get renamed?"
    return found


def _db_with_one_session(when: datetime | None = None) -> AnalyticsDB:
    db = AnalyticsDB(db_path=":memory:")
    db.insert_messages([{
        "id": "m1", "session_id": "s1", "project_hash": "p1",
        "timestamp": (when or datetime.now(timezone.utc)).isoformat(),
        "model": "claude-opus-4-6", "input_tokens": 10, "output_tokens": 5,
        "cache_read_tokens": 980, "cache_create_tokens": 10, "estimated_cost_usd": 0.5,
        "cost_usd": None, "cost_source": "estimate", "is_subagent": 0,
    }])
    return db


def test_overview_page_reads_only_fields_the_overview_sends():
    src = _code("usage-overview.js")
    ov = _db_with_one_session().get_overview(days=1)
    read = _fields(src, "overview", at_least={"cache_hit_ratio", "total_tokens", "total_cost_usd"})
    assert read <= set(ov), read - set(ov)
    breakdown = src[src.index("function _renderProjectBreakdown"):src.index("function _renderTodaySummary")]
    row = ov["project_breakdown"][0]
    read = _fields(breakdown, "p", at_least={"project_hash", "cost_usd"})
    assert read <= set(row), read - set(row)


def test_sessions_page_reads_only_fields_the_session_list_sends():
    row = _db_with_one_session().get_session_list(days=1)[0]
    read = _fields(_code("usage-sessions.js"), "s", at_least={"cache_hit_ratio", "total_tokens", "duration_minutes"})
    assert read <= set(row), read - set(row)


def test_trends_page_reads_only_fields_the_daily_summaries_send():
    """The rollup leaves daily_summaries.total_tokens at 0, so a page reading it
    drew a flat zero Tokens series; it must sum the parts the rollup does write."""
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    db = _db_with_one_session(when=yesterday)
    db.rollup_daily_summaries(yesterday.strftime("%Y-%m-%d"))
    row = db.get_daily_summaries(days=3)[0]
    read = _fields(_code("usage-trends.js"), "s", at_least={"date", "input_tokens", "cache_read_tokens"})
    assert read <= set(row), read - set(row)
    assert "total_tokens" not in read
    assert row["input_tokens"] + row["output_tokens"] + row["cache_read_tokens"] + row["cache_create_tokens"] == 1005


def test_every_page_turns_the_cache_fraction_into_a_percent():
    """The API sends 0-1; a page that prints it raw shows 98% as '1%'."""
    db = _db_with_one_session()
    assert 0 < db.get_overview(days=1)["cache_hit_ratio"] <= 1
    assert 0 < db.get_session_list(days=1)[0]["cache_hit_ratio"] <= 1
    for name in ("usage-overview.js", "usage-sessions.js", "usage-trends.js"):
        src = _code(name)
        for m in re.finditer(r"[\w\]\)?]+\.cache_hit_ratio", src):
            assert re.search(r"_usagePct\(\s*$", src[:m.start()]), f"{name}: raw {m.group(0)} near: {src[m.start() - 40:m.end() + 20]!r}"
