"""The Keep Awake control of the dashboard sidebar (js/components/keep-awake.js).

Node runs one script: a small DOM, then the real app.js (for its API client)
and the real keep-awake.js, as index.html loads them. The elements of the DOM
come from index.html, with their classes, so a renamed id fails here. The
server answers are test data: tests/unit/service/test_keep_awake.py covers
the API.
"""

import json
import re
import shutil
from pathlib import Path

import pytest

from tests._node_page_harness import node_program, run_node

WEB = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web"
SOURCES = [WEB / "js" / "app.js", WEB / "js" / "components" / "keep-awake.js"]

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

_PAGE = r"""
const byId = {};
function makeEl() {
    const classes = new Set();
    return {
        attributes: {}, children: [], listeners: {}, textContent: '', disabled: false,
        set id(name) { byId[name] = this; },
        set className(names) { classes.clear(); names.split(' ').forEach((c) => classes.add(c)); },
        classList: {
            add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
            toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
        },
        setAttribute(name, value) { this.attributes[name] = value; },
        addEventListener(type, run) { this.listeners[type] = run; },
        replaceChildren(...nodes) { this.children = nodes; },
        focus() { document.activeElement = this; },
    };
}
for (const [id, classes] of __ELEMENTS__) Object.assign(makeEl(), { id, className: classes });
global.document = {
    documentElement: { dataset: {} }, activeElement: null, createElement: makeEl,
    addEventListener() {}, querySelectorAll: () => [], getElementById: (id) => byId[id] || null,
};
global.localStorage = { getItem: () => null, setItem() {} };
global.window = { location: { hash: '' }, addEventListener() {} };
const pushed = {};
global.jackedWS = { on: (type, run) => { pushed[type] = run; } };
// One zone and one language on every machine; the options stay those of the page.
const realTime = Date.prototype.toLocaleTimeString;
Date.prototype.toLocaleTimeString = function (_, options) {
    return realTime.call(this, 'en-US', { ...options, timeZone: 'UTC' });
};
const realDay = Date.prototype.toLocaleDateString;
Date.prototype.toLocaleDateString = function (_, options) {
    return realDay.call(this, 'en-US', { ...options, timeZone: 'UTC' });
};
Date.prototype.toDateString = function () { return this.toISOString().slice(0, 10); };

const OFF = { supported: true, active: false, until: null, note: 'A note.', error: null };
const FOREVER = { ...OFF, active: true };
const TIMED = { ...FOREVER, until: '2027-01-01T15:45:00.250000+00:00' };
let answer = OFF;
let refusal = null;
const requests = [];
global.fetch = async (path, { method, body }) => {
    requests.push([method, path, body === undefined ? null : JSON.parse(body)]);
    // A refused browser may still read the state, as on the real server.
    if (refusal && method !== 'GET') return { ok: false, status: 403, json: async () => ({ error: { message: refusal } }) };
    return { ok: true, status: 200, json: async () => answer };
};
// The label that the user sees, or null while the button is hidden.
const shown = () => (byId['btn-keep-awake'].classList.contains('hidden') ? null : byId['keep-awake-label'].textContent);
"""


def _run(tmp_path, snippet):
    page = (WEB / "index.html").read_text(encoding="utf-8")
    elements = re.findall(r'<\w+ id="([\w-]*keep-awake[\w-]*)"(?: class="([^"]*)")?', page)
    scripts = "\n;\n".join(path.read_text(encoding="utf-8") for path in SOURCES)
    body = _PAGE.replace("__ELEMENTS__", json.dumps(elements)) + scripts
    program = node_program(body, snippet, start="Date.UTC(2027, 0, 1, 12)")
    return run_node(tmp_path, program, "keep_awake.js")


def test_the_button_says_what_keep_awake_does_and_hides_where_it_cannot_work(tmp_path):
    """The server sends no event when a hold ends, so the page must ask it at the end time."""
    seen = _run(tmp_path, r"""
const seen = { 'before the first answer': shown() };
bindKeepAwake();
const nextDay = { ...FOREVER, until: '2027-01-02T11:00:00+00:00' };
const states = { unsupported: { ...OFF, supported: false }, off: OFF, 'no end': FOREVER, 'next day': nextDay, timed: TIMED };
for (const [name, state] of Object.entries(states)) {
    answer = state;
    await pushed.keep_awake_changed();
    seen[name] = shown();
}
answer = FOREVER;  // another Jacked server on the computer took the end away
await advance(3.75 * 3600000 + 1000);
await flush();
seen['at the end, changed elsewhere'] = shown();
answer = { ...FOREVER, until: '2027-01-01T20:00:00+00:00' };
await pushed.keep_awake_changed();
answer = OFF;
await advance(5 * 3600000);
await flush();
seen['after the end'] = shown();
out(seen);
""")
    # ICU puts a narrow no-break space before PM.
    assert {name: text and re.sub(r"\s", " ", text) for name, text in seen.items()} == {
        "before the first answer": None,
        "unsupported": None,
        "off": "Keep Awake",
        "no end": "Awake until turned off",
        "next day": "Awake until 11:00 AM Sat",
        "timed": "Awake until 3:45 PM",
        "at the end, changed elsewhere": "Awake until turned off",
        "after the end": "Keep Awake",
    }


def test_each_menu_choice_sends_its_request_and_a_refusal_keeps_the_label(tmp_path):
    result = _run(tmp_path, r"""
const toasts = [];
showToast = (message) => toasts.push(message);
bindKeepAwake();
await flush();
requests.length = 0;
const menu = byId['keep-awake-menu'];
async function choose(label, state) {
    answer = state;
    byId['btn-keep-awake'].listeners.click();
    menu.children.find((item) => item.textContent === label).listeners.click();
    await flush();
    return shown();
}
await choose('For 2 hours', TIMED);
const labels = [await choose('Until I turn it off', FOREVER)];
refusal = 'This browser may not change it.';
labels.push(await choose('Turn off', FOREVER));
refusal = null;
labels.push(await choose('Turn off', OFF));
out({ requests, labels, toasts, menuClosed: menu.classList.contains('hidden') });
""")
    assert result["requests"] == [
        ["POST", "/api/keep-awake", {"minutes": 120}],
        ["POST", "/api/keep-awake", {}],
        ["DELETE", "/api/keep-awake", None],
        ["GET", "/api/keep-awake", None],  # after a refusal the page reads the state again
        ["DELETE", "/api/keep-awake", None],
    ]
    assert result["labels"] == ["Awake until turned off", "Awake until turned off", "Keep Awake"]
    assert result["toasts"] == ["This browser may not change it."]
    assert result["menuClosed"] is True
