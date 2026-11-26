"""The dashboard page holds one live WebSocket, and a replaced socket runs no handler.

Before this fix, a tab wake while the socket was still CONNECTING made
``forceReconnect()`` close that socket and open a new one at once. The closed
socket's ``onclose`` then scheduled a second ``connect()``, which overwrote
``jackedWS.ws`` while the socket from ``forceReconnect()`` stayed open with its
``onmessage``. Each orphan handled every broadcast again, so each broadcast
rebuilt the accounts view once per orphan. Five wakes left six open sockets.

The web UI is plain browser JS with no bundler, so these tests drive ``node``
from pytest. Each case evals ``websocket.js`` with a fake ``WebSocket`` class
and a fake clock. The fake server opens every CONNECTING socket and delivers a
broadcast to every OPEN socket, so an orphan socket shows in the counts.
Skipped when node is not on PATH.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEBSOCKET_JS = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web" / "js" / "websocket.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

# eval is safe here: it only executes first-party source checked into this
# repo, and it is the only way to load a non-module browser script in node.
# `const jackedWS` does not leak out of eval, so the eval exports it.
_HARNESS = r"""
const fs = require('fs');
const realSetImmediate = setImmediate;

// Every error that a timer callback, an event handler or a promise throws.
// The page code catches handler errors and logs them, so the harness reads
// console.error too. _run() fails a test whose list is not the expected one.
const errors = [];
const noteError = (e) => errors.push(String((e && e.stack) || e).split('\n')[0]);
process.on('unhandledRejection', noteError);

// Fake clock: setTimeout callbacks run only when the test advances time.
let now = 0;
let nextTimerId = 1;
const timers = new Map();  // id -> { at, fn }
global.setTimeout = (fn, ms) => {
    const id = nextTimerId++;
    timers.set(id, { at: now + (ms || 0), fn });
    return id;
};
global.clearTimeout = (id) => { timers.delete(id); };
Date.now = () => now;
// Move the clock with no timer callback, as a hidden tab that the browser
// throttles does.
const skip = (ms) => { now += ms; };
const flush = () => new Promise((resolve) => realSetImmediate(resolve));
async function advance(ms) {
    const end = now + ms;
    for (;;) {
        await flush();
        let dueId = null;
        let due = null;
        for (const [id, t] of timers) {
            if (t.at <= end && (due === null || t.at < due.at)) { dueId = id; due = t; }
        }
        if (due === null) break;
        timers.delete(dueId);
        now = Math.max(now, due.at);
        try {
            const r = due.fn();
            if (r && typeof r.catch === 'function') r.catch(noteError);
        } catch (e) {
            noteError(e);
        }
    }
    now = end;
    await flush();
}

// Fake WebSocket. close() is asynchronous, as in browsers.
const sockets = [];
class FakeWebSocket {
    constructor(url) {
        this.url = url;
        this.readyState = FakeWebSocket.CONNECTING;
        this.onopen = null;
        this.onmessage = null;
        this.onclose = null;
        this.onerror = null;
        sockets.push(this);
    }
    close() {
        if (this.readyState === FakeWebSocket.CLOSING || this.readyState === FakeWebSocket.CLOSED) return;
        this.readyState = FakeWebSocket.CLOSING;
        setTimeout(() => {
            this.readyState = FakeWebSocket.CLOSED;
            if (this.onclose) this.onclose({ type: 'close' });
        }, 0);
    }
    // Test hooks: the server side of one socket.
    _serverOpen() {
        if (this.readyState !== FakeWebSocket.CONNECTING) return;
        this.readyState = FakeWebSocket.OPEN;
        if (this.onopen) this.onopen({ type: 'open' });
    }
    _serverMessage(obj) {
        if (this.readyState !== FakeWebSocket.OPEN) return;
        if (this.onmessage) this.onmessage({ data: JSON.stringify(obj) });
    }
    _serverDrop() {
        if (this.readyState === FakeWebSocket.CLOSED) return;
        this.readyState = FakeWebSocket.CLOSED;
        if (this.onclose) this.onclose({ type: 'close' });
    }
}
FakeWebSocket.CONNECTING = 0;
FakeWebSocket.OPEN = 1;
FakeWebSocket.CLOSING = 2;
FakeWebSocket.CLOSED = 3;
global.WebSocket = FakeWebSocket;

// The server: it accepts every pending socket and broadcasts to every open one.
const serverAcceptAll = () => sockets.forEach((s) => s._serverOpen());
const serverBroadcast = (obj) => sockets.forEach((s) => s._serverMessage(obj));
const openCount = () => sockets.filter((s) => s.readyState === FakeWebSocket.OPEN).length;
const liveCount = () => sockets.filter(
    (s) => s.readyState === FakeWebSocket.OPEN || s.readyState === FakeWebSocket.CONNECTING).length;

// A minimal DOM. The visibilitychange listener is kept so a test can wake the tab.
const docListeners = {};
global.location = { protocol: 'http:', host: 'dashboard.test' };
global.window = { jackedState: {} };
global.document = {
    visibilityState: 'visible',
    addEventListener: (type, fn) => { (docListeners[type] = docListeners[type] || []).push(fn); },
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => (id === 'upgrade-modal' ? upgradeModal : null),
};
let upgradeModal = null;
// Mirrors header.js _startHealthPolling: it returns at once while a poll
// runs, and the poll ends at its 30 s deadline (endHealthPoll).
let healthPolls = 0;
let healthPollRunning = false;
global._startHealthPolling = () => {
    if (healthPollRunning) return;
    healthPollRunning = true;
    healthPolls++;
};
const endHealthPoll = () => { healthPollRunning = false; };
const wake = () => (docListeners.visibilitychange || []).forEach((fn) => fn());
console.log = () => {};
console.warn = () => {};
console.error = (...args) => noteError(args.map((a) => (a && a.stack) ? String(a.stack).split('\n')[0] : String(a)).join(' '));

eval(fs.readFileSync(__TARGET__, 'utf8') + '\n;globalThis.jackedWS = jackedWS;');

const out = (o) => process.stdout.write('\n' + JSON.stringify(Object.assign({}, o, { __errors: errors })) + '\n');
(async () => {
__SNIPPET__
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""


def _run(tmp_path, snippet, errors=()):
    """Run a snippet. It fails when the page threw or logged an error that
    is not in ``errors`` (substrings, in order)."""
    program = _HARNESS.replace("__TARGET__", json.dumps(str(WEBSOCKET_JS))).replace("__SNIPPET__", snippet)
    script = tmp_path / "ws_harness.js"
    script.write_bytes(program.encode("utf-8"))
    proc = subprocess.run(
        ["node", str(script)], capture_output=True, text=True,
        encoding="utf-8", timeout=30,
    )
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    result = json.loads(lines[-1])
    seen = result.pop("__errors", [])
    assert len(seen) == len(errors) and all(e in s for e, s in zip(errors, seen)), (
        f"unexpected page errors: {seen}")
    return result


def test_five_wakes_while_connecting_leave_one_socket_open(tmp_path):
    """A wake while the socket connects must not start a second socket."""
    result = _run(tmp_path, r"""
jackedWS.connect();
for (let i = 0; i < 5; i++) {
    wake();
    await advance(10);
}
// Inside the open deadline (10 s). On the old code the stale reconnect
// timers fire at 1, 2 and 4 s here, and at 8 and 15 s below.
await advance(5000);
serverAcceptAll();
await advance(60000);
out({ open: openCount(), live: liveCount(), created: sockets.length,
      currentIsOpen: jackedWS.isConnected() });
""")
    assert result["open"] == 1, result
    assert result["live"] == 1, result
    assert result["created"] == 1, result
    assert result["currentIsOpen"] is True


def test_a_message_on_a_replaced_socket_runs_no_handler(tmp_path):
    """A replaced socket loses its handlers, and its late events run nothing."""
    result = _run(tmp_path, r"""
let runs = 0;
jackedWS.on('probe', () => { runs++; });
jackedWS.connect();
serverAcceptAll();
await advance(10);
const first = jackedWS.ws;

// 1. A message the replaced socket queued before the replacement is dropped.
let release;
const gate = new Promise((resolve) => { release = resolve; });
let slowRuns = 0;
jackedWS.on('slow', async () => { slowRuns++; await gate; });
first._serverMessage({ type: 'slow' });
first._serverMessage({ type: 'probe' });   // queued behind the slow handler
await flush();
const capturedOnMessage = first.onmessage;
jackedWS.connect();                        // replaces `first`
release();
await advance(10);
const runsAfterQueued = runs;

// 2. The replaced socket has no handlers.
const detached = [first.onopen, first.onmessage, first.onclose, first.onerror].every((h) => h === null);

// 3. A handler reference captured before the replacement runs nothing.
capturedOnMessage({ data: JSON.stringify({ type: 'probe' }) });
await advance(10);

out({ runsAfterQueued, slowRuns, detached, runs, firstClosed: first.readyState >= 2 });
""")
    assert result["slowRuns"] == 1
    assert result["runsAfterQueued"] == 0, "a message queued on a replaced socket must be dropped"
    assert result["detached"] is True
    assert result["runs"] == 0
    assert result["firstClosed"] is True


def test_the_close_of_a_replaced_socket_schedules_no_reconnect(tmp_path):
    """Only the current socket's onclose schedules a reconnect."""
    result = _run(tmp_path, r"""
jackedWS.connect();
serverAcceptAll();
await advance(10);
const first = jackedWS.ws;
const capturedOnClose = first.onclose;
jackedWS.forceReconnect();                 // replaces `first`
serverAcceptAll();
await advance(10);
const second = jackedWS.ws;
capturedOnClose({ type: 'close' });        // a late close event of the replaced socket
await advance(60000);
const createdAfterReplacedClose = sockets.length;
const timerAfterReplacedClose = jackedWS._reconnectTimer;

// The current socket's close still schedules a reconnect.
second._serverDrop();
const timerAfterCurrentClose = jackedWS._reconnectTimer !== null;
await advance(1500);                       // the 1 s backoff, inside the open deadline
out({ createdAfterReplacedClose, timerAfterReplacedClose, timerAfterCurrentClose,
      createdAfterCurrentClose: sockets.length, current: jackedWS.ws === sockets[sockets.length - 1] });
""")
    assert result["createdAfterReplacedClose"] == 2, result
    assert result["timerAfterReplacedClose"] is None, result
    assert result["timerAfterCurrentClose"] is True
    assert result["createdAfterCurrentClose"] == 3
    assert result["current"] is True


def test_force_reconnect_clears_a_pending_reconnect_timer(tmp_path):
    """forceReconnect() clears a pending reconnect timer, also while it does not connect.

    Production cannot reach this state (a CONNECTING socket with a pending
    reconnect timer). The test builds it only to pin the timer clear.
    """
    result = _run(tmp_path, r"""
jackedWS.connect();                        // current socket is CONNECTING
jackedWS._scheduleReconnect();             // a reconnect timer is pending
const pendingBefore = jackedWS._reconnectTimer !== null;
jackedWS.forceReconnect();
const timerAfter = jackedWS._reconnectTimer;
await advance(5000);                       // inside the open deadline
out({ pendingBefore, timerAfter, created: sockets.length, live: liveCount() });
""")
    assert result["pendingBefore"] is True
    assert result["timerAfter"] is None, result
    assert result["created"] == 1, result
    assert result["live"] == 1, result


def test_a_broadcast_runs_each_handler_once_after_three_reconnects(tmp_path):
    """After three reconnects of three kinds, one broadcast runs each handler once."""
    result = _run(tmp_path, r"""
const runs = { typed: 0, wildcard: 0 };
jackedWS.on('sessions_changed', () => { runs.typed++; });
jackedWS.on('*', (msg) => { if (msg.type === 'sessions_changed') runs.wildcard++; });
jackedWS.connect();

// 1. A wake while the socket connects.
wake();
await advance(10);
serverAcceptAll();
await advance(20000);
serverAcceptAll();

// 2. The server drops the socket, and the backoff timer reconnects.
jackedWS.ws._serverDrop();
await advance(5000);
serverAcceptAll();

// 3. A wake after the socket went CLOSING (a zombie socket).
jackedWS.ws.readyState = WebSocket.CLOSING;
wake();
await advance(5000);
serverAcceptAll();
await advance(20000);
serverAcceptAll();

serverBroadcast({ type: 'sessions_changed' });
await advance(10);
out({ runs, open: openCount(), currentIsOpen: jackedWS.isConnected() });
""")
    assert result["open"] == 1, result
    assert result["runs"] == {"typed": 1, "wildcard": 1}, result
    assert result["currentIsOpen"] is True


def test_a_handshake_that_hangs_is_replaced_after_the_open_deadline(tmp_path):
    """A socket that stays CONNECTING is retired at 10 s, and the backoff makes one new socket."""
    result = _run(tmp_path, r"""
jackedWS.connect();
const first = jackedWS.ws;
await advance(9999);
const beforeDeadline = { created: sockets.length, live: liveCount() };
await advance(1001 + 1000);                // the 10 s deadline, then the 1 s backoff
const afterDeadline = { created: sockets.length, live: liveCount(),
    firstDetached: [first.onopen, first.onmessage, first.onclose, first.onerror].every((h) => h === null),
    firstClosed: first.readyState >= 2 };
serverAcceptAll();
await advance(10);
out({ beforeDeadline, afterDeadline, open: openCount(), live: liveCount(),
      currentIsOpen: jackedWS.isConnected(), deadlineCleared: jackedWS._openDeadline === null });
""")
    assert result["beforeDeadline"] == {"created": 1, "live": 1}
    after = result["afterDeadline"]
    assert after["created"] == 2, result
    assert after["live"] == 1, result
    assert after["firstDetached"] is True
    assert after["firstClosed"] is True
    assert result["open"] == 1
    assert result["live"] == 1
    assert result["currentIsOpen"] is True
    assert result["deadlineCleared"] is True


def test_a_socket_retired_while_closing_still_starts_the_health_poll(tmp_path):
    """An upgrade modal waits on the health poll, so a socket retired mid-close must start it."""
    result = _run(tmp_path, r"""
upgradeModal = { dataset: {} };            // an upgrade modal that is not terminal
jackedWS.connect();
serverAcceptAll();
await advance(10);
jackedWS.ws.readyState = WebSocket.CLOSING; // its close event has not arrived yet
wake();
await advance(10);
const pollsAfterRetire = healthPolls;
// The cleanup runs once for each outage: a second run in the same outage adds nothing.
jackedWS._onDisconnected();
const pollsAfterRepeat = healthPolls;
serverAcceptAll();
await advance(10);
const openAfterReplace = openCount();
// A new outage after the replacement opened runs the cleanup again.
endHealthPoll();
jackedWS.ws._serverDrop();
out({ pollsAfterRetire, openAfterReplace, pollsAfterRepeat, pollsAfterNextOutage: healthPolls });
""")
    assert result["pollsAfterRetire"] == 1, result
    assert result["openAfterReplace"] == 1
    assert result["pollsAfterRepeat"] == 1
    assert result["pollsAfterNextOutage"] == 2


def test_pings_every_keepalive_interval_keep_the_socket(tmp_path):
    """Server pings every 30 s keep an OPEN socket alive; pings run no handler."""
    result = _run(tmp_path, r"""
let pingRuns = 0;
jackedWS.on('ping', () => { pingRuns++; });
jackedWS.on('*', () => { pingRuns++; });
jackedWS.connect();
serverAcceptAll();
for (let i = 0; i < 10; i++) {
    await advance(30000);
    jackedWS.ws._serverMessage({ type: 'ping' });
}
await advance(30000);
out({ created: sockets.length, open: openCount(), pingRuns });
""")
    assert result == {"created": 1, "open": 1, "pingRuns": 0}


def test_silence_past_the_limit_replaces_the_socket(tmp_path):
    """75 s with no message on an OPEN socket retires it and makes one new socket."""
    result = _run(tmp_path, r"""
jackedWS.connect();
serverAcceptAll();
const first = jackedWS.ws;
await advance(74999);
const beforeLimit = sockets.length;
await advance(1);
const afterLimit = { created: sockets.length, firstClosed: first.readyState >= 2,
    firstDetached: [first.onopen, first.onmessage, first.onclose, first.onerror].every((h) => h === null) };
serverAcceptAll();
await advance(10);
out({ beforeLimit, afterLimit, open: openCount(), live: liveCount() });
""")
    assert result["beforeLimit"] == 1
    assert result["afterLimit"] == {"created": 2, "firstClosed": True, "firstDetached": True}
    assert result["open"] == 1
    assert result["live"] == 1


def test_a_wake_after_the_silence_limit_replaces_the_socket_at_once(tmp_path):
    """A hidden tab throttles timers, so the wake itself replaces a socket past the silence limit."""
    result = _run(tmp_path, r"""
jackedWS.connect();
serverAcceptAll();
await advance(10);
const first = jackedWS.ws;
skip(60000);                               // under the limit: the wake keeps the socket
wake();
const afterEarlyWake = sockets.length;
skip(20000);                               // past the limit, and no timer ran
wake();
const afterLateWake = sockets.length;
serverAcceptAll();
await advance(10);
out({ afterEarlyWake, afterLateWake, firstClosed: first.readyState >= 2, open: openCount() });
""")
    assert result["afterEarlyWake"] == 1
    assert result["afterLateWake"] == 2
    assert result["firstClosed"] is True
    assert result["open"] == 1


def test_the_upgrade_health_poll_restarts_on_each_disconnect(tmp_path):
    """A restart over 30 s ends the first health poll; the next failed reconnect starts a new one."""
    result = _run(tmp_path, r"""
upgradeModal = { dataset: {} };            // an upgrade modal that is not terminal
jackedWS.connect();
serverAcceptAll();
await advance(10);
jackedWS.ws._serverDrop();                 // the server goes down for the restart
const afterFirstClose = healthPolls;
endHealthPoll();                           // header.js: the poll hit its 30 s deadline
await advance(1000);                       // the 1 s backoff makes a new socket
const reconnecting = jackedWS.ws;
reconnecting._serverDrop();                // the server is still down: this connect fails
out({ afterFirstClose, afterSecondClose: healthPolls,
      sameOutage: jackedWS._disconnectHandled, created: sockets.length });
""")
    assert result["afterFirstClose"] == 1
    assert result["afterSecondClose"] == 2, result
    assert result["sameOutage"] is True
    assert result["created"] == 2

