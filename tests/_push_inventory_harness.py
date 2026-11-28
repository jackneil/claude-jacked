"""The node harness of the push event tests.

The web UI is plain browser JS with no bundler, so the push tests drive
``node`` from pytest. One eval loads the real scripts of SOURCES in one
scope, as the browser loads them into one global scope. The harness gives
them a fake ``WebSocket``, a fake clock (``setTimeout`` and
``setInterval``), a minimal DOM and a ``fetch`` that records each path.
``#content`` counts each ``innerHTML`` write, which is one rebuild of the
view.

The tests that use it: test_web_js_push_inventory.py (each event and the
fallback poll), test_web_js_push_usage.py (a usage push patches in place)
and test_web_js_push_credentials.py (the credentials notice).
"""

import json
import subprocess
from pathlib import Path


WEB_JS = Path(__file__).resolve().parents[1] / "jacked" / "data" / "web" / "js"
SOURCES = [
    WEB_JS / "app.js",
    WEB_JS / "accounts-gate.js",
    WEB_JS / "components" / "auto-swap.js",
    WEB_JS / "components" / "auto-swap-pause.js",
    WEB_JS / "components" / "decision-detail.js",
    WEB_JS / "components" / "account-actions.js",
    WEB_JS / "websocket.js",
    WEB_JS / "account-push.js",
    WEB_JS / "usage-card-patch.js",
]



ACCOUNTS = "/api/auth/accounts?include_inactive=true"
SESSIONS = "/api/auth/session-states?staleness=60"
CREDENTIAL = "/api/auth/active-credential"
SWAP_LOG = "/api/settings/swap-log?limit=20"
DECISION_LOG = "/api/settings/decision-log?limit=100&action=swap&action=manual_switch"
POLL_PATHS = {ACCOUNTS, SESSIONS, CREDENTIAL}



# eval is safe here: it only executes first-party source checked into this
# repo, and it is the only way to load non-module browser scripts in node.
_HARNESS = r"""
const fs = require('fs');
const realSetImmediate = setImmediate;

// Every error that a timer callback, an event handler or a promise throws.
// The page code catches handler errors and logs them, so the harness reads
// console.error too. _run() fails a test whose list is not the expected one.
const errors = [];
const noteError = (e) => errors.push(String((e && e.stack) || e).split('\n')[0]);
process.on('unhandledRejection', noteError);

// Fake clock: timer callbacks run only when the test advances time.
let now = 0;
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

// Fake WebSocket, as in test_web_js_websocket_single_socket.py.
const sockets = [];
class FakeWebSocket {
    constructor(url) {
        this.readyState = FakeWebSocket.CONNECTING;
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
const serverAcceptAll = () => sockets.forEach((s) => s._serverOpen());
const serverSend = (obj) => sockets.forEach((s) => s._serverMessage(obj));
const serverDropAll = () => sockets.forEach((s) => s._serverDrop());

// A minimal DOM.
const elements = {};
function makeEl(id) {
    const el = {
        id, children: [], dataset: {}, style: {}, value: '',
        classList: { add() {}, remove() {}, contains: () => false, toggle() {} },
        appendChild(child) { this.children.push(child); return child; },
        prepend(child) { this.children.unshift(child); },
        replaceChildren(...nodes) { this.children = nodes; },
        remove() {}, setAttribute() {}, addEventListener() {},
        querySelector: () => null, querySelectorAll: () => [],
        get childNodes() { return this.children; },
        set textContent(v) { this.children = []; this._text = v; },
        get textContent() { return this._text || ''; },
        innerHTML: '',
    };
    if (id) elements[id] = el;
    return el;
}
let rebuilds = 0;
const content = makeEl('content');
Object.defineProperty(content, 'innerHTML', {
    get: () => '', set: () => { rebuilds++; },
});
makeEl('swap-history-container');
makeEl('decision-log-container');
const toasts = makeEl('toast-container');
// Account cards, found by data-account-id as the page finds them.
const cards = {};
const docListeners = {};
global.document = {
    visibilityState: 'visible',
    addEventListener: (type, fn) => { (docListeners[type] = docListeners[type] || []).push(fn); },
    getElementById: (id) => elements[id] || null,
    querySelector: (sel) => {
        const m = /^\[data-account-id="(\d+)"\]$/.exec(sel);
        return m ? (cards[m[1]] || null) : null;
    },
    querySelectorAll: () => [],
    createElement: () => makeEl(null),
    body: makeEl('body'),
};
global.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
global.window = {
    location: { hash: '#accounts' },
    addEventListener() {},
    innerWidth: 1280,
};
global.location = { protocol: 'http:', host: 'dashboard.test' };
global.escapeHtml = (s) => String(s == null ? '' : s);
// The account card renderer (accounts.js) is not under test. Each call
// returns new markup, so each render through the gate writes #content: these
// tests count the renders that an event causes. The gate itself is in
// test_web_js_accounts_rerender_gate.py.
let renderSeq = 0;
global.renderAccounts = () => '<div>' + (++renderSeq) + '</div>';
console.log = () => {};
console.warn = () => {};
console.error = (...args) => noteError(args.map((a) => (a && a.stack) ? String(a.stack).split('\n')[0] : String(a)).join(' '));

// fetch records each path and answers with an empty value of its shape.
// A test can set the account list that /api/auth/accounts answers.
let accountRows = [];
const fetches = [];
// A test can hold the switch POST open: set holdUse to a promise.
let holdUse = null;
global.fetch = async (path) => {
    fetches.push(path);
    if (holdUse && path.endsWith('/use')) await holdUse;
    let body = {};
    if (path.startsWith('/api/auth/accounts')) body = accountRows;
    else if (path.startsWith('/api/auth/session-states')) body = { sessions: [], desired_global: null };
    else if (path.startsWith('/api/auth/active-credential')) body = { account_id: 1, allow_credential_activation: true };
    else if (path.startsWith('/api/settings/swap-log')) body = { swaps: [], swaps_last_24h: 0 };
    else if (path.startsWith('/api/settings/decision-log')) body = [];
    return { ok: true, status: 200, json: async () => body };
};

eval(__SOURCES__ + '\n;globalThis.jackedWS = jackedWS;'
    + '\n;bindAccountEvents = function () {}; bindAutoSwapEvents = function () {};'
    // The one-second time-value tick is not a poll: it reads nothing.
    + '\n;_startCheckCountdown = function () {};');
const window_ = window;
window_.jackedState.sessionStalenessMs = 3600000;

const out = (o) => process.stdout.write('\n' + JSON.stringify(Object.assign({}, o, { __errors: errors })) + '\n');
const take = () => fetches.splice(0, fetches.length);
// Advance the clock while the server sends its keepalive ping every 30 s,
// as jacked/api/main.py does, so the silence watchdog keeps the socket.
async function advanceLive(ms) {
    for (let left = ms; left > 0; left -= 30000) {
        await advance(Math.min(30000, left));
        serverSend({ type: 'ping' });
    }
}
// Open the socket, let the open refresh finish, and clear the counts.
async function openSocket() {
    jackedWS.connect();
    serverAcceptAll();
    await advance(10);
    take();
    rebuilds = 0;
}
(async () => {
__SNIPPET__
})().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""



def _run(tmp_path, snippet, errors=()):
    """Run a snippet. It fails when the page threw or logged an error that
    is not in ``errors`` (substrings, in order)."""
    sources = "\n;\n".join(p.read_text(encoding="utf-8") for p in SOURCES)
    program = _HARNESS.replace("__SOURCES__", json.dumps(sources)).replace("__SNIPPET__", snippet)
    script = tmp_path / "push_harness.js"
    script.write_bytes(program.encode("utf-8"))
    proc = subprocess.run(
        ["node", str(script)], capture_output=True, text=True,
        encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    result = json.loads(lines[-1])
    seen = result.pop("__errors", [])
    assert len(seen) == len(errors) and all(e in s for e, s in zip(errors, seen)), (
        f"unexpected page errors: {seen}")
    return result


def _deliver(tmp_path, event, payload=None):
    return _run(tmp_path, f"""
await openSocket();
serverSend({{ type: {json.dumps(event)}, payload: {json.dumps(payload or {})} }});
await advance(10);
out({{ fetches: take(), rebuilds }});
""")
