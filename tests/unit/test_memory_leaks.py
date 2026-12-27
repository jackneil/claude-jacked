"""Targeted regression tests for server memory and lifecycle leaks."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from jacked.web import oauth as oauth_mod


def test_cancel_active_flows_cancels_immediately_without_retention_sleep(tmp_path):
    """Shutting down must cancel OAuth waits promptly without sleeping 300s."""

    async def _run():
        oauth_mod.reset_locks()
        flow_manual = oauth_mod.OAuthFlow(db=MagicMock(), manual=True)
        flow_manual._status = "pending"
        oauth_mod._active_flows[flow_manual.flow_id] = flow_manual
        t_manual = oauth_mod._spawn_flow_task(flow_manual._expire_manual_flow())

        flow_browser = oauth_mod.OAuthFlow(db=MagicMock(), manual=False)
        flow_browser._status = "pending"
        runner = SimpleNamespace(cleanup=AsyncMock())
        oauth_mod._active_flows[flow_browser.flow_id] = flow_browser
        t_browser = oauth_mod._spawn_flow_task(flow_browser._wait_for_callback(runner))

        await asyncio.sleep(0)  # allow tasks to enter wait_for
        start = time.monotonic()
        await oauth_mod.cancel_active_flows()
        elapsed = time.monotonic() - start

        assert elapsed < 1.0
        assert t_manual.cancelled()
        assert t_browser.cancelled()
        runner.cleanup.assert_awaited_once()
        assert oauth_mod._active_flows == {}
        assert oauth_mod._flow_tasks == set()

    asyncio.run(_run())


def test_oauth_start_bind_failure_does_not_leak_active_flows():
    async def _run():
        oauth_mod.reset_locks()
        flow = oauth_mod.OAuthFlow(db=MagicMock(), manual=False)
        with patch("jacked.web.oauth.web.TCPSite.start", new=AsyncMock(side_effect=OSError("port in use"))):
            try:
                await flow.start()
            except OSError:
                pass
        assert flow.flow_id not in oauth_mod._active_flows

    asyncio.run(_run())


def test_analytics_live_monitor_prunes_stale_active_files_and_seeds_from_db(tmp_path):
    from jacked.web import analytics_monitor, analytics_paths

    file_a = tmp_path / "a.jsonl"
    file_b = tmp_path / "b.jsonl"
    file_a.write_text('{"id": "1"}\n', encoding="utf-8")
    file_b.write_text('{"id": "2"}\n', encoding="utf-8")

    # Seed scan_state at exact file size so pass 1 skips it, pass 2 prunes it,
    # and pass 3 re-seeds it from get_scan_state (does not reset to 0).
    file_a_size = file_a.stat().st_size
    recorded_offsets = {str(file_a): file_a_size}
    fake_db = SimpleNamespace(
        get_scan_state=lambda p: {"last_byte_offset": recorded_offsets[p]} if p in recorded_offsets else None,
        insert_messages=lambda msgs: None,
    )
    app = SimpleNamespace(state=SimpleNamespace(analytics_db=fake_db, ws_registry=None))

    batches = iter([
        [(file_a, file_a_size)],
        [(file_b, file_b.stat().st_size)],
        [(file_a, file_a_size)],
    ])
    ticks = iter([True, True, True, False])
    parse_offsets = []

    def fake_parse(path, offset):
        parse_offsets.append((path.name, offset))
        return [], offset + 5

    async def fake_next_tick(_name):
        return next(ticks, False)

    async def _run():
        with patch("jacked.api.loop_switches.next_tick", side_effect=fake_next_tick), \
                patch("jacked.web.analytics_paths.get_claude_data_dirs", return_value=[tmp_path]), \
                patch("jacked.web.analytics_scanner.parse_jsonl_from_offset", side_effect=fake_parse), \
                patch.object(analytics_paths.ActiveTranscripts, "poll", side_effect=lambda *_: next(batches, [])), \
                patch("jacked.web.analytics_monitor.asyncio.sleep", new=AsyncMock()):
            await analytics_monitor.live_monitor_loop(app)

    asyncio.run(_run())

    # 1st pass: a.jsonl starts at recorded 100 -> won't re-parse because size <= 100
    # 2nd pass: b.jsonl starts at 0 (no scan state), parses; a.jsonl pruned from active_files
    # 3rd pass: a.jsonl returns; seeded again from get_scan_state (100), not 0!
    assert parse_offsets == [("b.jsonl", 0)]


def test_close_loop_db_connection_closes_analytics_db_loop_connection():
    from jacked.api.main import _close_loop_db_connection
    from jacked.web.analytics_db import AnalyticsDB

    adb = AnalyticsDB(":memory:")
    conn = adb._get_connection()
    app = SimpleNamespace(state=SimpleNamespace(db=None, analytics_db=adb))

    asyncio.run(_close_loop_db_connection(app))

    assert getattr(adb._local, "connection", None) is None
    assert app.state.analytics_db is None
    # Closing left connection closed.
    try:
        conn.execute("SELECT 1")
        closed = False
    except Exception:
        closed = True
    assert closed
