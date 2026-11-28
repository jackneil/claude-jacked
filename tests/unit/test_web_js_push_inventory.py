"""Each push event makes the page refetch its endpoint, and the poll runs only
while the socket is closed.

The usage push is in test_web_js_push_usage.py, and the credentials notice
is in test_web_js_push_credentials.py. The node harness is
tests/_push_inventory_harness.py. Skipped when node is not on PATH.
"""

import shutil

import pytest

from tests._push_inventory_harness import (
    ACCOUNTS, CREDENTIAL, DECISION_LOG, POLL_PATHS, SESSIONS, SWAP_LOG, _deliver, _run,
)

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


# Each event: the endpoints that it must refetch, and whether it renders the
# accounts view (a render keeps the drawn swap log and decision log).
INVENTORY = {
    "accounts_changed": ({ACCOUNTS, CREDENTIAL}, True),
    "credentials_changed": ({CREDENTIAL, ACCOUNTS, SESSIONS}, True),
    "remote_access_changed": ({CREDENTIAL}, True),
    "sessions_changed": ({SESSIONS, ACCOUNTS}, True),
    "swap_log_changed": ({SWAP_LOG}, False),
    "decision_log_entry": ({DECISION_LOG}, False),
}


@pytest.mark.parametrize("event", sorted(INVENTORY))
def test_each_event_makes_the_page_refetch_its_endpoint(tmp_path, event):
    expected, rebuilds = INVENTORY[event]
    result = _deliver(tmp_path, event)
    fetched = set(result["fetches"])
    assert expected <= fetched, result
    assert result["rebuilds"] == (1 if rebuilds else 0), result
    if not rebuilds:
        assert fetched == expected, result



def test_a_swap_write_reloads_the_swap_log_without_a_view_rebuild(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
const box = document.getElementById('swap-history-container');
box.children = [];
serverSend({ type: 'swap_log_changed', payload: {} });
await advance(10);
out({ fetches: take(), rebuilds, drawn: box.children.length });
""")
    assert result == {"fetches": [SWAP_LOG], "rebuilds": 0, "drawn": 1}


def test_a_swap_event_off_the_accounts_view_fetches_nothing(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
delete elements['swap-history-container'];
serverSend({ type: 'swap_log_changed', payload: {} });
await advance(10);
out({ fetches: take() });
""")
    assert result == {"fetches": []}


def test_no_poll_runs_while_the_socket_is_open(tmp_path):
    result = _run(tmp_path, r"""
startPolling();            // the page starts the poll before the socket opens
await openSocket();
const afterOpen = intervalCount();
startPolling();            // a later caller cannot start it while open
const afterCall = intervalCount();
await advanceLive(30 * 60 * 1000);
out({ afterOpen, afterCall, fetches: take(), rebuilds });
""")
    assert result["afterOpen"] == 0
    assert result["afterCall"] == 0
    assert result["fetches"] == []
    assert result["rebuilds"] == 0


def test_the_poll_runs_while_the_socket_is_closed(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
serverDropAll();
await advance(10);
const intervals = intervalCount();
take();
// The page reconnects with backoff; the server stays down for 95 s.

for (let i = 0; i < 95; i++) await advance(1000);
const closedFetches = take();
serverAcceptAll();
await advance(10);
take();
await advanceLive(10 * 60 * 1000);
out({ intervals, closedFetches, openFetches: take(), intervalsAfter: intervalCount() });
""")
    assert result["intervals"] == 1
    polled = [p for p in result["closedFetches"] if p in POLL_PATHS]
    # Three 30 s ticks in 95 s, each one reads the three values.
    assert sorted(polled) == sorted(list(POLL_PATHS) * 3), result
    # The logs have only socket events: each tick reads them too.
    assert result["closedFetches"].count(SWAP_LOG) == 3, result
    assert result["closedFetches"].count(DECISION_LOG) == 3, result
    assert result["openFetches"] == []
    assert result["intervalsAfter"] == 0


def test_a_tick_after_the_socket_opened_stops_the_poll(tmp_path):
    """The socket can open between two ticks: the tick then polls nothing."""
    result = _run(tmp_path, r"""
startPolling();
jackedWS.connect();
const ws = jackedWS.ws;
// Open the socket with no onopen, as if the open event were still queued.
ws.readyState = WebSocket.OPEN;
await advance(30000);
out({ fetches: take().filter((p) => p !== '/api/version'), intervals: intervalCount() });
""")
    assert result == {"fetches": [], "intervals": 0}



def test_a_silent_socket_with_a_hung_handshake_starts_the_poll(tmp_path):
    """Open, then 75 s of silence: the watchdog replaces the socket. The new
    handshake hangs for 10 s: the open deadline retires it, and the poll starts."""
    result = _run(tmp_path, r"""
await openSocket();
const first = jackedWS.ws;
await advance(75000);                 // no ping: the watchdog fires
const replaced = jackedWS.ws !== first && jackedWS.ws.readyState === WebSocket.CONNECTING;
const intervalsWhileConnecting = intervalCount();
await advance(10000);                 // the handshake never finishes
const intervalsAfterDeadline = intervalCount();
take();
await advance(30000);
out({ replaced, intervalsWhileConnecting, intervalsAfterDeadline,
      polled: take().filter((p) => p === '/api/auth/accounts?include_inactive=true'
          || p === '/api/auth/session-states?staleness=60'
          || p === '/api/auth/active-credential').sort() });
""")
    assert result["replaced"] is True
    assert result["intervalsWhileConnecting"] == 0
    assert result["intervalsAfterDeadline"] == 1
    assert result["polled"] == sorted(POLL_PATHS)
