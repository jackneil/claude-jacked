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
        due.fn();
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
    getElementById: () => null,
};
const wake = () => (docListeners.visibilitychange || []).forEach((fn) => fn());
console.log = () => {};
console.warn = () => {};

eval(fs.readFileSync(__TARGET__, 'utf8') + '\n;globalThis.jackedWS = jackedWS;');

const out = (o) => process.stdout.write('\n' + JSON.stringify(o) + '\n');
(async () => {
__SNIPPET__
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""


def _run(tmp_path, snippet):
    program = _HARNESS.replace("__TARGET__", json.dumps(str(WEBSOCKET_JS))).replace("__SNIPPET__", snippet)
    script = tmp_path / "ws_harness.js"
    script.write_bytes(program.encode("utf-8"))
    proc = subprocess.run(
        ["node", str(script)], capture_output=True, text=True,
        encoding="utf-8", timeout=30,
    )
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def test_five_wakes_while_connecting_leave_one_socket_open(tmp_path):
    """A wake while the socket connects must not start a second socket."""
    result = _run(tmp_path, r"""
jackedWS.connect();
for (let i = 0; i < 5; i++) {
    wake();
    await advance(10);
}
// Past the longest backoff (15 s), so every stale reconnect timer fires.
await advance(60000);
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
await advance(60000);
out({ createdAfterReplacedClose, timerAfterReplacedClose, timerAfterCurrentClose,
      createdAfterCurrentClose: sockets.length, current: jackedWS.ws === sockets[sockets.length - 1] });
""")
    assert result["createdAfterReplacedClose"] == 2, result
    assert result["timerAfterReplacedClose"] is None, result
    assert result["timerAfterCurrentClose"] is True
    assert result["createdAfterCurrentClose"] == 3
    assert result["current"] is True


def test_force_reconnect_clears_a_pending_reconnect_timer(tmp_path):
    """forceReconnect() clears a pending reconnect timer, also while it does not connect."""
    result = _run(tmp_path, r"""
jackedWS.connect();                        // current socket is CONNECTING
jackedWS._scheduleReconnect();             // a reconnect timer is pending
const pendingBefore = jackedWS._reconnectTimer !== null;
jackedWS.forceReconnect();
const timerAfter = jackedWS._reconnectTimer;
await advance(60000);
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
await advance(60000);
serverAcceptAll();

// 2. The server drops the socket, and the backoff timer reconnects.
jackedWS.ws._serverDrop();
await advance(60000);
serverAcceptAll();

// 3. A wake after the socket went CLOSING (a zombie socket).
jackedWS.ws.readyState = WebSocket.CLOSING;
wake();
await advance(60000);
serverAcceptAll();
await advance(60000);
serverAcceptAll();

serverBroadcast({ type: 'sessions_changed' });
await advance(10);
out({ runs, open: openCount(), currentIsOpen: jackedWS.isConnected() });
""")
    assert result["open"] == 1, result
    assert result["runs"] == {"typed": 1, "wildcard": 1}, result
    assert result["currentIsOpen"] is True
