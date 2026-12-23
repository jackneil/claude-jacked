"""The node harness of the push event tests.

The web UI is plain browser JS with no bundler, so the push tests drive
``node`` from pytest. One eval loads the real scripts of SOURCES in one
scope, as the browser loads them into one global scope. The shared core
(the fake clock, the fake ``WebSocket`` and the error list) is in
tests/_node_page_harness.py. This harness adds a minimal DOM and a
``fetch`` that records each path.
``#content`` counts each ``innerHTML`` write, which is one rebuild of the
view.

The tests that use it: test_web_js_push_inventory.py (each event and the
fallback poll), test_web_js_push_usage.py (a usage push patches in place)
and test_web_js_push_credentials.py (the credentials notice).
"""

import json
from pathlib import Path

from tests._node_page_harness import node_program, run_node


WEB_JS = Path(__file__).resolve().parents[1] / "jacked" / "data" / "web" / "js"
SOURCES = [
    WEB_JS / "app.js",
    WEB_JS / "accounts-gate.js",
    WEB_JS / "components" / "auto-swap.js",
    WEB_JS / "components" / "auto-swap-pause.js",
    WEB_JS / "components" / "decision-detail.js",
    WEB_JS / "components" / "swap-log.js",
    WEB_JS / "components" / "account-menu.js",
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



_HARNESS = r"""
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

// fetch records each path and answers with an empty value of its shape.
// A test can set the account list that /api/auth/accounts answers.
let accountRows = [];
const fetches = [];
// A test can hold the switch POST open: set holdUse to a promise.
let holdUse = null;
// The account that the active credential resolves to (null: not resolved).
let activeAccount = 1;
global.fetch = async (path) => {
    fetches.push(path);
    if (holdUse && path.endsWith('/use')) await holdUse;
    let body = {};
    if (path.startsWith('/api/auth/accounts')) body = accountRows;
    else if (path.startsWith('/api/auth/session-states')) body = { sessions: [], desired_global: null };
    else if (path.startsWith('/api/auth/active-credential')) body = { account_id: activeAccount, allow_credential_activation: true };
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
"""



def _run(tmp_path, snippet, errors=()):
    """Run a snippet. It fails when the page threw or logged an error that
    is not in ``errors`` (substrings, in order)."""
    sources = "\n;\n".join(p.read_text(encoding="utf-8") for p in SOURCES)
    program = node_program(_HARNESS, snippet, sources=sources)
    return run_node(tmp_path, program, "push_harness.js", errors=errors)


def _deliver(tmp_path, event, payload=None):
    return _run(tmp_path, f"""
await openSocket();
serverSend({{ type: {json.dumps(event)}, payload: {json.dumps(payload or {})} }});
await advance(10);
out({{ fetches: take(), rebuilds }});
""")
