"""The "Xm ago" age of an active session stays within the resurrection floor.

The server sends sessions_changed for an activity step of the floor (5 min,
jacked/api/session_diff.py) or more, and nothing for a shorter step: a
heartbeat inside an active session broadcasts nothing (plan Task 2). So a
session that stays active moves its activity time with no push, and the
page showed a growing age ("40m ago" for a session in use) until the fade
read. The page now reads the session states again once at activity plus the
floor, when that time is after its last read. An idle session costs one
read; an active session costs at most one read per floor. The node harness
is tests/_accounts_gate_harness.py. Skipped when node is not on PATH.
"""

import shutil

import pytest

from tests._accounts_gate_harness import SESSIONS, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

MIN = 60000

# The page reads a session that was active one minute ago.
_ACTIVE_SETUP = r"""
accountRows = [account()];
sessionRows = [session(now - 60000)];
await mount();
const reads = () => take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
"""


def test_an_active_session_is_read_again_one_floor_after_its_activity(tmp_path):
    result = _run(tmp_path, _ACTIVE_SETUP + r"""
// The session stays active: each heartbeat moves its activity with no push.
const activeAt = now + 3 * 60000;
sessionRows = [session(activeAt)];
await advance(3 * 60000);
const early = reads();
const before = textOf('ago');
await advance(1 * 60000 + 2000);       // activity + 5 min passes
out({ early, atFloor: reads(), before, after: textOf('ago'), writes });
""")
    assert result["early"] == 0, "no read before activity + floor"
    assert result["before"] == [" · 4m ago"]
    assert result["atFloor"] == 1
    assert result["after"] == [" · 1m ago"], "the age comes from the new activity time"
    assert result["writes"] == 0, "same markup: the time is patched in place"


def test_an_idle_session_gets_one_read_and_then_none(tmp_path):
    result = _run(tmp_path, _ACTIVE_SETUP + r"""
// The server returns the same activity time: the session is idle.
await advance(30 * 60000);
out({ reads: reads(), writes, text: textOf('ago') });
""")
    assert result == {"reads": 1, "writes": 0, "text": [" · 31m ago"]}


def test_an_active_session_is_read_at_most_once_per_floor(tmp_path):
    result = _run(tmp_path, _ACTIVE_SETUP + r"""
// A heartbeat each minute for 20 minutes, with no push.
let total = 0;
for (let i = 0; i < 20; i++) {
    sessionRows = [session(now)];
    await advance(60000);
    total += reads();
}
out({ total, text: textOf('ago') });
""")
    assert 3 <= result["total"] <= 5, result
    ago = result["text"][0]
    assert ago in (" · just now", " · 1m ago", " · 2m ago", " · 3m ago", " · 4m ago",
                   " · 5m ago"), ago


def test_a_session_read_more_than_a_floor_after_its_activity_gets_no_extra_read(tmp_path):
    """A later step is a floor or more past the copy: the server pushes it."""
    result = _run(tmp_path, r"""
accountRows = [account()];
sessionRows = [session(now - 6 * 60000)];
await mount();
await advance(20 * 60000);
out({ reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length });
""")
    assert result == {"reads": 0}


def test_no_session_read_runs_while_the_page_is_hidden(tmp_path):
    result = _run(tmp_path, _ACTIVE_SETUP + r"""
document.visibilityState = 'hidden';
(docListeners.visibilitychange || []).forEach((fn) => fn());
await advance(10 * 60000);
const hidden = reads();
document.visibilityState = 'visible';
(docListeners.visibilitychange || []).forEach((fn) => fn());
await advance(2000);
out({ hidden, shown: reads() });
""")
    # The refresh on show reads once. The read time that passed while the
    # page was hidden adds no second read.
    assert result == {"hidden": 0, "shown": 1}


def test_the_session_read_is_not_a_poll_of_the_open_socket(tmp_path):
    """The read follows the data. With no session shown, nothing reads."""
    result = _run(tmp_path, r"""
accountRows = [account()];
sessionRows = [];
await mount();
await advance(60 * 60000);
out({ reads: take().filter((p) => p.startsWith('/api/auth/session-states')).length });
""")
    assert result == {"reads": 0}
    assert SESSIONS == "/api/auth/session-states?staleness=60"


def test_the_read_moves_a_session_that_became_the_newest_to_the_top(tmp_path):
    """With the sessions grouped by repo, the groups sort by the newest
    activity. A heartbeat with no push moves the older session past the
    other one; the read one floor after its shown activity puts it first."""
    result = _run(tmp_path, r"""
accountRows = [account()];
window.jackedState.sessionGroupByRepo = true;
const alpha = (at) => session(at, { session_id: 'aaaa1111', repo_path: '/work/alpha' });
const beta = (at) => session(at, { session_id: 'bbbb2222', repo_path: '/work/beta' });
sessionRows = [alpha(now - 60000), beta(now - 2 * 60000)];
await mount();
const order = () => (html.indexOf('>alpha<') < html.indexOf('>beta<') ? ['alpha', 'beta'] : ['beta', 'alpha']);
const before = order();
sessionRows = [alpha(now - 60000), beta(now + 60000)];   // beta stays active: no push
await advance(2 * 60000);
const early = { order: order(), writes };
await advance(1 * 60000 + 2000);                         // beta's shown activity + 5 min passes
out({ before, early, after: order(), writes,
      reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length });
""")
    assert result["before"] == ["alpha", "beta"]
    assert result["early"] == {"order": ["alpha", "beta"], "writes": 0}, "no read before the floor"
    assert result["after"] == ["beta", "alpha"]
    assert result["writes"] == 1, "one rebuild for the new order"
    assert result["reads"] == 1
