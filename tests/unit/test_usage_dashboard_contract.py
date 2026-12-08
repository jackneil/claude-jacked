"""The token-usage pages read only fields their endpoints actually send (#388).

The overview, sessions and trends components each read record fields by name.
When the names drifted from what AnalyticsDB returns, the pages rendered zeros,
a 1% cache rate and $0.00 with no error anywhere, because neither side's tests
looked at the other. These tests read the field names out of the JS and check
them against real AnalyticsDB output.
"""

import re
from datetime import datetime, timezone
from pathlib import Path

from jacked.web.analytics_db import AnalyticsDB

WEB = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web" / "js" / "components"


def _fields(source: str, var: str) -> set[str]:
    """Fields read as `<var>.<name>`, except those with a `??` fallback after them."""
    return {m.group(1) for m in re.finditer(rf"\b{var}\.([a-z_]+)\b(?!\s*\?\?)", source)}


def _db_with_one_session() -> AnalyticsDB:
    db = AnalyticsDB(db_path=":memory:")
    db.insert_messages([{
        "id": "m1", "session_id": "s1", "project_hash": "p1",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": "claude-opus-4-6", "input_tokens": 10, "output_tokens": 5,
        "cache_read_tokens": 980, "cache_create_tokens": 10, "estimated_cost_usd": 0.5,
        "cost_usd": None, "cost_source": "estimate", "is_subagent": 0,
    }])
    return db


def test_overview_page_reads_only_fields_the_overview_sends():
    src = (WEB / "usage-overview.js").read_text(encoding="utf-8")
    ov = _db_with_one_session().get_overview(days=1)
    assert _fields(src, "overview") <= set(ov), _fields(src, "overview") - set(ov)
    breakdown = src[src.index("function _renderProjectBreakdown"):src.index("function _renderTodaySummary")]
    row = ov["project_breakdown"][0]
    assert _fields(breakdown, "p") <= set(row), _fields(breakdown, "p") - set(row)


def test_sessions_page_reads_only_fields_the_session_list_sends():
    src = (WEB / "usage-sessions.js").read_text(encoding="utf-8")
    row = _db_with_one_session().get_session_list(days=1)[0]
    assert _fields(src, "s") <= set(row), _fields(src, "s") - set(row)


def test_every_page_turns_the_cache_fraction_into_a_percent():
    """The API sends 0-1; a page that prints it raw shows 98% as '1%'."""
    db = _db_with_one_session()
    assert 0 < db.get_overview(days=1)["cache_hit_ratio"] <= 1
    assert 0 < db.get_session_list(days=1)[0]["cache_hit_ratio"] <= 1
    for name in ("usage-overview.js", "usage-sessions.js"):
        src = (WEB / name).read_text(encoding="utf-8")
        for m in re.finditer(r"[a-z_]+\.cache_hit_ratio", src):
            before = src[max(0, m.start() - 10):m.start()]
            assert before.endswith("_usagePct("), f"{name}: raw {m.group(0)} near: {src[m.start() - 40:m.end() + 20]!r}"
