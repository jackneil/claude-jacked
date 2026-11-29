"""The next-check countdown keeps the real poll schedule across a refetch.

Only the usage_poll_updated push carries the active poll schedule
(_poll_interval, _poll_tier, _last_poll_at). GET /api/auth/accounts has no
such fields. Each push that refetches the accounts (accounts_usage_changed
about 3 s after each poll, sessions_changed, credentials_changed,
accounts_changed) replaced the account rows, so the countdown fell back to
the 300 s default from the usage read, with no tier. loadAccounts now keeps
the schedule of the account that the last poll read. The node harness is
tests/_accounts_gate_harness.py. Skipped when node is not on PATH.
"""

import shutil

import pytest

from tests._accounts_gate_harness import _SETUP, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

_POLL = r"""
jackedWS.connect();
serverAcceptAll();
await advance(10);
const pollAt = Math.floor(now / 1000);
const poll = () => serverSend({ type: 'usage_poll_updated', payload: { account_id: 1, account_data: {
    usage_cached_at: pollAt, _poll_interval: 60, _poll_tier: 'critical', _last_poll_at: pollAt } } });
// The poll wrote the usage read, so the next accounts read has it.
accountRows = [account({ usage_cached_at: pollAt })];
const schedule = () => {
    const a = window.jackedState.accounts.find((x) => x.id === 1);
    const span = renderCacheAge(a.usage_cached_at, 1);
    return { interval: /data-interval="(\d+)"/.exec(span)[1], tier: (/data-tier="([^"]*)"/.exec(span) || [])[1] || '' };
};
"""


def test_the_poll_schedule_survives_the_usage_refetch_after_the_poll(tmp_path):
    result = _run(tmp_path, _SETUP + _POLL + r"""
poll();
await advance(10);
const afterPoll = schedule();
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
out({ afterPoll, afterRefetch: schedule() });
""")
    assert result["afterPoll"] == {"interval": "60", "tier": "critical"}
    assert result["afterRefetch"] == {"interval": "60", "tier": "critical"}


def test_a_poll_that_lands_during_a_refetch_survives_it(tmp_path):
    """The socket runs its handlers one by one, so this order needs a read
    outside the socket queue: a user action, or the tab that shows again."""
    result = _run(tmp_path, _SETUP + _POLL + r"""
let release;
holdAccounts = new Promise((r) => { release = r; });
const reading = loadAccounts();
await advance(10);
poll();                                // merges into the rows that the read replaces
await advance(10);
holdAccounts = null;
release();
await reading;
await advance(10);
out({ afterRefetch: schedule() });
""")
    assert result["afterRefetch"] == {"interval": "60", "tier": "critical"}


@pytest.mark.parametrize("event", ["sessions_changed", "credentials_changed", "accounts_changed"])
def test_each_refetch_event_keeps_the_poll_schedule(tmp_path, event):
    result = _run(tmp_path, _SETUP + _POLL + f"""
poll();
await advance(10);
serverSend({{ type: '{event}', payload: {{}} }});
await advance(10);
out({{ afterRefetch: schedule() }});
""", errors=())
    assert result["afterRefetch"] == {"interval": "60", "tier": "critical"}


def test_only_the_account_that_the_last_poll_read_keeps_a_schedule(tmp_path):
    """The poll moves to the new active account. The old account must not
    keep an old schedule: it would count down from an old poll time."""
    result = _run(tmp_path, r"""
accountRows = [account(), account({ id: 2, email: 'b@example.test' })];
sessionRows = [];
await mount();
""" + _POLL.replace("accountRows = [account({ usage_cached_at: pollAt })];",
                    "accountRows = [account({ usage_cached_at: pollAt }), account({ id: 2, email: 'b@example.test' })];") + r"""
poll();
await advance(60000);
serverSend({ type: 'usage_poll_updated', payload: { account_id: 2, account_data: {
    usage_cached_at: pollAt + 60, _poll_interval: 240, _poll_tier: 'warning', _last_poll_at: pollAt + 60 } } });
await advance(10);
await loadAccounts();
const byId = (id) => window.jackedState.accounts.find((x) => x.id === id);
out({ one: byId(1)._poll_interval === undefined, two: byId(2)._poll_interval, tier: byId(2)._poll_tier });
""")
    assert result == {"one": True, "two": 240, "tier": "warning"}
