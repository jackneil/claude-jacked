"""The "Xm ago" age and the order of an active session come from a server push.

The session watcher broadcasts sessions_changed when the activity time of a
session is the floor (5 min, jacked/api/session_diff.py) or more past the
value of its last broadcast; a heartbeat within the floor sends nothing
(the plan Task 2 ruling, as amended). The page does not read the session
states again on a timer while the socket is open: the fade read is the one
read that a time starts. A push with only a new activity time patches the
time value in place (test_web_js_accounts_rerender_gate.py,
test_a_heartbeat_only_change_patches_the_time_and_does_no_dom_write). The
node harness is tests/_accounts_gate_harness.py. Skipped when node is not on
PATH.
"""

import shutil

import pytest

from tests._accounts_gate_harness import SESSIONS, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def test_an_active_session_with_no_push_starts_no_session_read(tmp_path):
    """A heartbeat each minute for 20 minutes, with no push: no read. The
    fade time (60 min) is not reached."""
    result = _run(tmp_path, r"""
accountRows = [account()];
sessionRows = [session(now - 60000)];
await mount();
jackedWS.connect();
serverAcceptAll();
await advance(10);
take();
for (let i = 0; i < 20; i++) {
    sessionRows = [session(now)];
    serverSend({ type: 'ping' });          // the keepalive: the socket stays open
    await advance(60000);
}
out({ reads: take().filter((p) => p.startsWith('/api/auth/session-states')).length,
      sockets: sockets.length });
""")
    assert result == {"reads": 0, "sockets": 1}
    assert SESSIONS == "/api/auth/session-states?staleness=60"


def test_a_push_moves_a_session_that_became_the_newest_to_the_top(tmp_path):
    """With the sessions grouped by repo, the groups sort by the newest
    activity. The push for the heartbeat past the floor reads the sessions
    once, and the newer group moves to the top with one rebuild."""
    result = _run(tmp_path, r"""
accountRows = [account()];
window.jackedState.sessionGroupByRepo = true;
const alpha = (at) => session(at, { session_id: 'aaaa1111', repo_path: '/work/alpha' });
const beta = (at) => session(at, { session_id: 'bbbb2222', repo_path: '/work/beta' });
sessionRows = [alpha(now - 60000), beta(now - 6 * 60000)];
await mount();
jackedWS.connect();
serverAcceptAll();
await advance(10);
take();
writes = 0;
const order = () => (html.indexOf('>alpha<') < html.indexOf('>beta<') ? ['alpha', 'beta'] : ['beta', 'alpha']);
const before = order();
sessionRows = [alpha(now - 60000), beta(now)];
serverSend({ type: 'sessions_changed', payload: {} });
await advance(10);
out({ before, after: order(), writes,
      reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length });
""")
    assert result == {"before": ["alpha", "beta"], "after": ["beta", "alpha"], "writes": 1, "reads": 1}
