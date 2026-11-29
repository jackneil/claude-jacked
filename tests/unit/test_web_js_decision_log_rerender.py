"""The decision log does DOM work only when what it shows changes.

The server sends ``decision_log_entry`` for each auto-swap check, and the page
reads the log again (renderDecisionLog in components/auto-swap.js). The
default view shows swaps only, so most entries change nothing on the screen.
Each write rebuilds the rows: it leaves Blink heap behind, and it closes a
detail row that the user opened. So the render writes the container only
when its markup is not the last markup that it wrote in that container.

The render writes one holder element as the only child of the container,
and it keeps the markup of each holder. A rebuild of the Accounts view moves
the drawn holder into the new container, so the next render with the same
entries does no write, and an open detail row stays open. A render whose
filter is not the filter of the container any more (a newer toggle) draws
nothing: the newer render draws.

The tests use the node harness of the accounts gate,
tests/_accounts_gate_harness.py. Each decision log container that the
Accounts markup makes is a fake box. The box counts each DOM write
(innerHTML, textContent, appendChild and replaceChildren). Each child node
holds the detail rows of its own markup. Skipped when node is not on PATH.
"""

import shutil

import pytest

from tests._accounts_gate_harness import _SETUP, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

DECISION_LOG = "/api/settings/decision-log?limit=100&action=swap&action=manual_switch"
DECISION_LOG_ALL = "/api/settings/decision-log?limit=200"

# Put before _SETUP: the box must exist before the first render.
_LOG = r"""
// Each decision log container that the accounts markup makes gets a fake box.
// The box counts each DOM write on it (innerHTML, textContent, appendChild
// and replaceChildren). Each child node of a box holds the detail rows of
// its own markup, so a node that moves to a new box keeps its rows, as a
// real element keeps its state. A detail row is open when it has no
// "hidden" class.
const logBoxes = new Map();
function rowsOf(h) {
    const rows = {};
    for (const m of String(h).matchAll(/<tr id="([^"]+)" class="([^"]*)"/g)) {
        const cls = new Set(m[2].split(/\s+/).filter(Boolean));
        rows[m[1]] = { classList: {
            toggle: (c) => (cls.has(c) ? cls.delete(c) : cls.add(c)),
            contains: (c) => cls.has(c),
        } };
    }
    return rows;
}
const owned = (node) => {
    if (!node.rows) node.rows = rowsOf(node.innerHTML || '');
    return node;
};
function logBox(el) {
    const box = makeEl(el.id);
    box.dataset = el.dataset;
    box.writes = 0;
    Object.defineProperty(box, 'innerHTML', {
        get: () => box.children.map((c) => c.innerHTML || '').join(''),
        set: (v) => {
            box.writes++;
            const node = makeEl(null);
            node.innerHTML = String(v);
            box.children = [owned(node)];
        },
    });
    Object.defineProperty(box, 'textContent', {
        get: () => '',
        set: () => { box.writes++; box.children = []; },
    });
    Object.defineProperty(box, 'firstElementChild', { get: () => box.children[0] || null });
    Object.defineProperty(box, 'rows', {
        get: () => Object.assign({}, ...box.children.map((c) => c.rows || {})),
    });
    box.appendChild = (child) => {
        box.writes++;
        box.children.push(owned(child));
        return child;
    };
    box.replaceChildren = (...nodes) => {
        box.writes++;
        box.children = nodes.map(owned);
    };
    return box;
}
const pageEl = document.getElementById;
document.getElementById = (id) => {
    const el = pageEl(id);
    if (id !== 'decision-log-container' || !el) return el;
    if (!logBoxes.has(el)) logBoxes.set(el, logBox(el));
    return logBoxes.get(el);
};
const logNow = () => document.getElementById('decision-log-container');
function decision(id, action, at) {
    return {
        id, action, timestamp: iso(at),
        reason: action === 'swap' ? 'weekly critical' : 'below threshold',
        detail: { active: { label: 'Work', '5h': 40, '7d': 91 }, candidates: [],
                  should_swap: action === 'swap', cooldown_active: false },
    };
}
decisionRows = [decision(1, 'swap', now - 30 * 60000)];
"""

# Put after _SETUP: a decision_log_entry comes over the socket. The open
# handler reads the log again, so the tests count from after it.
_CONNECT = r"""
jackedWS.connect();
sockets.forEach((s) => s._serverOpen());
await advance(10);
take();
const entry = { type: 'decision_log_entry', payload: {} };
"""


def test_a_decision_log_render_with_the_same_entries_does_no_dom_write(tmp_path):
    result = _run(tmp_path, _LOG + _SETUP + r"""
const box = logNow();
const drawn = box.innerHTML;
const mounted = box.writes;
// The socket opens: its open handler reads the log again. The clock moves,
// and a server ping each minute keeps the socket open.
jackedWS.connect();
sockets.forEach((s) => s._serverOpen());
for (let i = 0; i < 7; i++) {
    serverSend({ type: 'ping' });
    await advance(60000);
}
const opened = sockets.length;
// A check: the default view shows swaps only, so the screen does not change.
decisionRows = [decision(2, 'stay', now)].concat(decisionRows);
take();
serverSend({ type: 'decision_log_entry', payload: {} });
await advance(10);
const fetched = take();
// The markup has no time that depends on the current time.
const shown = decisionRows.filter((r) => r.action === 'swap');
const today = renderDecisionLogTable(shown);
now += 3 * DAY;
const later = renderDecisionLogTable(shown);
out({ mounted, opened, writes: box.writes - mounted, sameBox: logNow() === box, same: box.innerHTML === drawn,
      shownRow: 'decision-detail-1' in box.rows, fetched, clockFree: today === later });
""")
    assert result["mounted"] >= 1, "the mount draws the log"
    assert result["opened"] == 1, "one socket stays open while the clock moves"
    assert result["writes"] == 0, result
    assert result["sameBox"] is True, "the accounts view did not rebuild"
    assert result["same"] is True
    assert result["shownRow"] is True
    assert DECISION_LOG in result["fetched"], "the entry reads the log"
    assert result["clockFree"] is True


def test_an_open_detail_row_stays_open_after_a_render_with_the_same_entries(tmp_path):
    result = _run(tmp_path, _LOG + _SETUP + _CONNECT + r"""
const box = logNow();
const row = box.rows['decision-detail-1'];
row.classList.toggle('hidden');            // the user opens the detail row
decisionRows = [decision(2, 'stay', now)].concat(decisionRows);
serverSend(entry);
await advance(60000);
serverSend(entry);
await advance(10);
const after = box.rows['decision-detail-1'];
out({ sameRow: after === row, open: !after.classList.contains('hidden'), fetched: take() });
""")
    assert result == {"sameRow": True, "open": True, "fetched": [DECISION_LOG, DECISION_LOG]}


def test_a_new_shown_entry_writes_the_log_once(tmp_path):
    result = _run(tmp_path, _LOG + _SETUP + _CONNECT + r"""
const box = logNow();
const start = box.writes;
decisionRows = [decision(2, 'swap', now)].concat(decisionRows);
serverSend(entry);
await advance(10);
const first = box.writes - start;
serverSend(entry);                         // the same entries again
await advance(10);
out({ first, writes: box.writes - start, fetched: take(),
      newRow: 'decision-detail-2' in box.rows, oldRow: 'decision-detail-1' in box.rows,
      button: box.innerHTML.includes('>Show all checks</button>') });
""")
    assert result["first"] == 1, result
    assert result["writes"] == 1, result
    assert result["fetched"] == [DECISION_LOG, DECISION_LOG]
    assert result["newRow"] is True and result["oldRow"] is True
    assert result["button"] is True


def test_the_filter_toggle_writes_the_log(tmp_path):
    # Both views get the same rows (swaps only), so only the button label
    # changes: the button is in the markup that the render compares.
    result = _run(tmp_path, _LOG + _SETUP + r"""
const box = logNow();
const start = box.writes;
take();
toggleDecisionLogFilter();
await advance(10);
const all = { writes: box.writes - start, fetched: take(), showAll: box.dataset.showAll,
              label: box.innerHTML.includes('>Show swaps only</button>') };
toggleDecisionLogFilter();
await advance(10);
const back = { writes: box.writes - start, fetched: take(), showAll: box.dataset.showAll,
               label: box.innerHTML.includes('>Show all checks</button>') };
out({ all, back });
""")
    assert result["all"] == {"writes": 1, "fetched": [DECISION_LOG_ALL], "showAll": "true", "label": True}
    assert result["back"] == {"writes": 2, "fetched": [DECISION_LOG], "showAll": "false", "label": True}


def test_a_new_container_element_gets_a_full_write(tmp_path):
    # Another route, then Accounts again: a new container that holds no
    # drawn log ("Loading..."), so the render writes the full log once.
    result = _run(tmp_path, _LOG + _SETUP + _CONNECT + r"""
const first = logNow();
const drawn = first.innerHTML;
renderSettings = () => '<div>settings</div>';
await renderRoute('settings');
await advance(10);
take();
await renderRoute('accounts');
await advance(10);
const second = logNow();
const fresh = second.writes;
serverSend(entry);                         // the same entries
await advance(10);
out({ newBox: second !== first, writes: fresh, after: second.writes,
      fetched: take().filter((p) => p.includes('decision-log')),
      full: second.innerHTML === drawn,
      button: second.innerHTML.includes('>Show all checks</button>'),
      row: 'decision-detail-1' in second.rows });
""")
    assert result == {
        "newBox": True, "writes": 1, "after": 1, "fetched": [DECISION_LOG, DECISION_LOG],
        "full": True, "button": True, "row": True,
    }


def test_a_rebuild_of_the_accounts_view_keeps_the_drawn_log_and_its_open_row(tmp_path):
    result = _run(tmp_path, _LOG + _SETUP + _CONNECT + r"""
const first = logNow();
const row = first.rows['decision-detail-1'];
row.classList.toggle('hidden');            // the user opens the detail row
const drawn = first.innerHTML;
// A real change rebuilds the accounts view. The gate moves the drawn log
// into the new container.
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
await advance(10);
const second = logNow();
const moved = second.writes;
serverSend(entry);                         // the same entries
await advance(10);
const after = second.rows['decision-detail-1'];
out({ rebuilt: writes, newBox: second !== first, writes: second.writes - moved,
      fetched: take().filter((p) => p.includes('decision-log')),
      same: second.innerHTML === drawn, sameRow: after === row,
      open: !after.classList.contains('hidden') });
""")
    assert result == {
        "rebuilt": 1, "newBox": True, "writes": 0, "fetched": [DECISION_LOG],
        "same": True, "sameRow": True, "open": True,
    }


def test_a_slow_read_of_an_older_toggle_does_not_draw_over_a_newer_one(tmp_path):
    # Two fast toggles: "all checks" (a slow read), then "swaps only" again
    # (a quick read). The slow read answers last. The log must show the
    # filter that the container holds, with its label.
    result = _run(tmp_path, _LOG + _SETUP + r"""
decisionRows = [decision(2, 'stay', now)].concat(decisionRows);
const quick = global.fetch;
global.fetch = (path) => {
    const answer = quick(path);
    return path.includes('limit=200')
        ? new Promise((resolve) => setTimeout(() => resolve(answer), 500))
        : answer;
};
const box = logNow();
const start = box.writes;
take();
toggleDecisionLogFilter();                 // to "all checks": the slow read
toggleDecisionLogFilter();                 // back to "swaps only": the quick read
await advance(10);
const mid = { writes: box.writes - start, showAll: box.dataset.showAll };
await advance(600);                        // the slow read answers
out({ mid, writes: box.writes - start, fetched: take(), showAll: box.dataset.showAll,
      label: box.innerHTML.includes('>Show all checks</button>'),
      wrongLabel: box.innerHTML.includes('>Show swaps only</button>'),
      check: 'decision-detail-2' in box.rows });
""")
    assert result["mid"] == {"writes": 0, "showAll": "false"}, result
    assert result["fetched"] == [DECISION_LOG_ALL, DECISION_LOG]
    assert result["showAll"] == "false"
    assert result["writes"] == 0, result
    assert result["label"] is True and result["wrongLabel"] is False
    assert result["check"] is False, "the swaps-only view shows no check"
