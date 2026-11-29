"""The shared core of the node harnesses of the dashboard tests.

The web UI is plain browser JS with no bundler, so the tests drive ``node``
from pytest. Each harness is one JS program: PRELUDE, then the DOM and the
``fetch`` of that harness, then the eval of the real scripts, then the test
snippet. PRELUDE holds the parts that every harness shares, so they cannot
drift apart:

- ``errors``: each error that a timer callback, an event handler or a
  promise throws, and each ``console.error`` line. ``run_node`` fails a test
  whose list is not the expected one.
- A fake clock. ``setTimeout`` and ``setInterval`` callbacks run only when
  the test calls ``advance(ms)``. ``skip(ms)`` moves the clock with no
  callback, as a hidden tab that the browser throttles. ``flush()`` lets
  20 rounds of pending promises settle.
- ``FakeWebSocket``. ``close()`` is asynchronous, as in browsers. The fake
  server opens a socket (``serverAcceptAll``), sends to each open socket
  (``serverSend``) and drops each socket (``serverDropAll``).
- ``out(obj)``: the result line that ``run_node`` reads.

The harnesses: tests/_accounts_gate_harness.py, tests/_push_inventory_harness.py
and tests/unit/test_web_js_websocket_single_socket.py.
"""

import json
import subprocess

# eval is safe in each harness: it only executes first-party source checked
# into this repo, and it is the only way to load non-module browser scripts
# in node.
PRELUDE = r"""
const fs = require('fs');
const realSetImmediate = setImmediate;

// Every error that a timer callback, an event handler or a promise throws.
// The page code catches handler errors and logs them, so the harness reads
// console.error too. run_node() fails a test whose list is not the expected one.
const errors = [];
const noteError = (e) => errors.push(String((e && e.stack) || e).split('\n')[0]);
process.on('unhandledRejection', noteError);

// Fake clock: timer callbacks run only when the test advances time.
let now = __START__;
let nextTimerId = 1;
const timers = new Map();  // id -> { at, fn, every }
global.setTimeout = (fn, ms) => {
    const id = nextTimerId++;
    timers.set(id, { at: now + (ms || 0), fn, every: 0 });
    return id;
};
global.setInterval = (fn, ms) => {
    const id = nextTimerId++;
    timers.set(id, { at: now + ms, fn, every: ms });
    return id;
};
global.clearTimeout = (id) => { timers.delete(id); };
global.clearInterval = (id) => { timers.delete(id); };
Date.now = () => now;
const intervalCount = () => [...timers.values()].filter((t) => t.every > 0).length;
// Move the clock with no timer callback, as a hidden tab that the browser
// throttles does.
const skip = (ms) => { now += ms; };
const flush = async () => {
    for (let i = 0; i < 20; i++) await new Promise((resolve) => realSetImmediate(resolve));
};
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
        now = Math.max(now, due.at);
        if (due.every > 0) due.at = now + due.every; else timers.delete(dueId);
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
        if (this.readyState >= FakeWebSocket.CLOSING) return;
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
        if (this.readyState === FakeWebSocket.OPEN && this.onmessage) {
            this.onmessage({ data: JSON.stringify(obj) });
        }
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
// The server: it accepts every pending socket and sends to every open one.
const serverAcceptAll = () => sockets.forEach((s) => s._serverOpen());
const serverSend = (obj) => sockets.forEach((s) => s._serverMessage(obj));
const serverDropAll = () => sockets.forEach((s) => s._serverDrop());

console.log = () => {};
console.warn = () => {};
console.error = (...args) => noteError(args.map((a) => (a && a.stack) ? String(a.stack).split('\n')[0] : String(a)).join(' '));

const out = (o) => process.stdout.write('\n' + JSON.stringify(Object.assign({}, o, { __errors: errors })) + '\n');
"""

_SNIPPET_WRAPPER = r"""
(async () => {
__SNIPPET__
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""


def node_program(body, snippet, start="0", sources=None):
    """The whole JS program: PRELUDE, the harness body and the snippet.

    The clock starts at ``start`` (a JS expression, epoch ms). ``sources``
    replaces ``__SOURCES__`` in the body as a JS string, after the other
    names, so a script text cannot hold a name that is replaced.
    """
    program = (PRELUDE + body + _SNIPPET_WRAPPER).replace("__START__", start).replace("__SNIPPET__", snippet)
    if sources is not None:
        program = program.replace("__SOURCES__", json.dumps(sources))
    return program


def run_node(tmp_path, program, name, errors=(), timeout=60):
    """Run a node program and return its last ``out()`` line as a dict.

    It fails when the page threw or logged an error that is not in
    ``errors`` (substrings, in order).
    """
    script = tmp_path / name
    script.write_bytes(program.encode("utf-8"))
    proc = subprocess.run(
        ["node", str(script)], capture_output=True, text=True,
        encoding="utf-8", timeout=timeout,
    )
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    result = json.loads(lines[-1])
    seen = result.pop("__errors", [])
    assert len(seen) == len(errors) and all(e in s for e, s in zip(errors, seen)), (
        f"unexpected page errors: {seen}")
    return result
