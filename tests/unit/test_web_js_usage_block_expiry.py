"""The usage block badge goes when the server would drop the block.

The server (jacked/service/usage_block.py usage_block_of_row) drops a block
with no reset time once its reading is more than USAGE_STALE_SECS old, and a
block with a reset time once that time passes. The page notes both times as
boundaries, but it rendered from its old copy of the account, so the badge
("Spend limit reached") stayed until an unrelated accounts read. The page
now applies the same two rules of the clock (usage.js usageBlockText). The
edge values are those of the usage_block.py doctests. Skipped when node is
not on PATH.
"""

import json
import shutil

import pytest

from tests._accounts_gate_harness import _run as _run_gate
from tests.unit.test_web_js_window_reason import _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

STALE = 30 * 60  # USAGE_STALE_SECS


def _text(tmp_path, block, now_s):
    acct = {"id": 1, "provider": "claude", "usage_cached_at": 1000, "usage_block": block}
    return _run(tmp_path, f"out(usageBlockText({json.dumps(acct)}, {now_s * 1000}));")


def test_a_block_with_no_reset_stands_while_its_reading_is_fresh(tmp_path):
    block = {"reason": "spend_limit", "resets_at": None, "read_at": 1000}
    assert _text(tmp_path, block, 1060)["label"] == "Spend limit reached"
    assert _text(tmp_path, block, 1000 + STALE)["label"] == "Spend limit reached"


def test_a_block_with_no_reset_goes_when_its_reading_is_stale(tmp_path):
    block = {"reason": "spend_limit", "resets_at": None, "read_at": 1000}
    assert _text(tmp_path, block, 1000 + STALE + 1) is None


def test_a_block_with_a_reset_goes_at_the_reset(tmp_path):
    block = {"reason": "limit_reached", "resets_at": "1970-01-01T00:20:00Z", "read_at": 1000}
    assert _text(tmp_path, block, 1199)["label"] == "Limit reached"
    assert _text(tmp_path, block, 1200) is None


def test_a_block_with_no_read_time_and_no_reset_stays(tmp_path):
    """The server sends no such block. The page cannot date it, so it keeps it."""
    assert _text(tmp_path, {"reason": "blocked"}, 10**9)["label"] == "Usage blocked"


def test_the_boundary_render_removes_the_badge_with_no_read(tmp_path):
    result = _run_gate(tmp_path, r"""
accountRows = [account({ usage_block: { reason: 'spend_limit', resets_at: null,
                                        read_at: Math.floor(now / 1000) - 29 * 60 } })];
sessionRows = [];
await mount();
const before = html.includes('Spend limit reached');
await advance(2 * 60000);
out({ before, after: html.includes('Spend limit reached'), writes,
      accountReads: take().filter((p) => p.startsWith('/api/auth/accounts')).length });
""")
    assert result == {"before": True, "after": False, "writes": 1, "accountReads": 0}
