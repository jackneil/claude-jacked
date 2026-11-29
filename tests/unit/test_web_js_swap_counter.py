"""The "N swaps / 24h" counter counts its trailing window down on an open page.

The count is a trailing 24 h window on the server, so it goes down with the
clock with no write and no event. The swap log reloads only on
swap_log_changed, so the counter kept the count of its last read ("3 swaps
/ 24h" days after the last swap). The server now also sends the time of each
committed swap in the window; the page counts them, and the boundary timer
renders the counter again when the oldest one leaves the window. No read
happens for it. The node harness is tests/_accounts_gate_harness.py.
Skipped when node is not on PATH.
"""

import shutil

import pytest

from tests._accounts_gate_harness import SWAP_LOG, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

HOUR = 3600000

# The one-second countdown tick reads nothing; without it, a fake day runs
# in a moment.
_NO_TICK = "_startCheckCountdown = function () {};\n"


def test_the_counter_counts_down_when_a_swap_leaves_the_window(tmp_path):
    result = _run(tmp_path, _NO_TICK + r"""
swapTimes = [iso(now - 23 * 3600000), iso(now - 2 * 3600000)];
accountRows = [account()];
sessionRows = [];
await mount();
const counter = () => document.getElementById('auto-swap-24h-counter').textContent;
const first = counter();
await advance(3600000 - 1000);
const before = counter();
const writesBefore = writes;
await advance(2000);                   // the older swap leaves the window
const after = counter();
const writesAtLeave = writes - writesBefore;
await advance(22 * 3600000);           // the other swap leaves it too
out({ first, before, after, last: counter(), writesAtLeave,
      logReads: take().filter((p) => p === '/api/settings/swap-log?limit=20').length });
""")
    assert result["first"] == "2 swaps / 24h"
    assert result["before"] == "2 swaps / 24h"
    assert result["after"] == "1 swaps / 24h"
    assert result["last"] == "0 swaps / 24h"
    # Other boundaries (a token threshold, midnight) can write in those
    # 22 hours. The swap that leaves the window writes nothing.
    assert result["writesAtLeave"] == 0, "the counter changes in place: no rebuild"
    assert result["logReads"] == 0, "the page counts its own copy: no read"


def test_a_new_swap_after_the_mount_sets_its_own_boundary(tmp_path):
    result = _run(tmp_path, _NO_TICK + r"""
swapTimes = [];
accountRows = [account()];
sessionRows = [];
await mount();
const counter = () => document.getElementById('auto-swap-24h-counter').textContent;
const empty = counter();
swapTimes = [iso(now)];
await reloadSwapLog();
const one = counter();
await advance(24 * 3600000 + 2000);
out({ empty, one, after: counter() });
""")
    assert result == {"empty": "0 swaps / 24h", "one": "1 swaps / 24h", "after": "0 swaps / 24h"}


def test_a_server_with_only_the_count_keeps_the_count(tmp_path):
    result = _run(tmp_path, _NO_TICK + r"""
swapsLast24hCount = 3;
accountRows = [account()];
sessionRows = [];
await mount();
await advance(2 * 3600000);
out({ counter: document.getElementById('auto-swap-24h-counter').textContent });
""")
    assert result == {"counter": "3 swaps / 24h"}
    assert SWAP_LOG == "/api/settings/swap-log?limit=20"
