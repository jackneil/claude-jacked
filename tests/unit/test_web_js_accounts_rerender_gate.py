"""The Accounts view does DOM work only when what it shows changes.

Each rebuild of the view (``content.innerHTML = renderAccounts(...)``) leaves
Blink heap behind, so the gate (accounts-gate.js) writes ``#content`` only
when the markup changes. The markup has no clock text: a text that changes
with the clock is a time value (``data-ts`` + ``data-fmt``) that
``formatTimeElements`` fills, and one timer renders through the gate at the
next time boundary (a fade time, a token threshold, local midnight).

These tests cover the write, the skip, and what a real rebuild keeps. The
time boundaries are in test_web_js_accounts_gate_boundaries.py, and a usage
patch is in test_web_js_accounts_gate_patch.py. The node harness is
tests/_accounts_gate_harness.py. Skipped when node is not on PATH.
"""

import shutil

import pytest

from tests._accounts_gate_harness import _SETUP, SESSIONS, SWAP_LOG, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def test_a_rerender_with_the_same_data_does_no_dom_write(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
const before = { ago: textOf('ago'), left: textOf('remaining'),
                 marker: timeEls.filter((e) => e.dataset.fmt === 'elapsed').map((e) => e.style.left) };
await advance(7 * 60000);              // the clock moves: ages, time left, the marker
rerenderAccountsView();
await advance(10);
const after = { ago: textOf('ago'), left: textOf('remaining'),
                marker: timeEls.filter((e) => e.dataset.fmt === 'elapsed').map((e) => e.style.left) };
out({ writes, fetches: take(), before, after, countdown: textOf('countdown') });
""")
    assert result["writes"] == 0, result
    assert SWAP_LOG not in result["fetches"], "a skip reads no log"
    assert result["before"]["ago"] == [" \u00b7 5m ago"]
    assert result["after"]["ago"] == [" \u00b7 12m ago"], "the formatter keeps the age current"
    assert result["before"]["left"] == ["3h"] and result["after"]["left"] == ["2h 52m"]
    assert len(result["after"]["marker"]) == 2
    assert result["after"]["marker"] != result["before"]["marker"], "the marker moves"
    # The last read was 8 minutes ago and the poll interval is 5 minutes.
    assert result["countdown"] == ["checking\u2026"]


def test_render_route_on_accounts_with_the_same_data_does_no_dom_write(tmp_path):
    """The visibility handler, the socket's open handler and the end of a bulk
    usage refresh all reach renderRoute() through refreshAndRender()."""
    result = _run(tmp_path, _SETUP + r"""
await advance(3 * 60000);
await refreshAndRender();
await advance(10);
const viaRefresh = writes;
await renderRoute('accounts');
await advance(10);
out({ viaRefresh, writes, fetched: take().includes('/api/auth/accounts?include_inactive=true') });
""")
    assert result == {"viaRefresh": 0, "writes": 0, "fetched": True}


def test_the_gate_has_no_force_path(tmp_path):
    """No caller needs a rebuild with the same markup (plan Task 4 inventory),
    so no option of the render functions can skip the gate."""
    result = _run(tmp_path, _SETUP + r"""
const draws = [drawAccountsView({ force: true })];
rerenderAccountsView({ force: true });
await refreshAndRender({ force: true });
await renderRoute('accounts', { force: true });
await advance(10);
out({ draws, writes, arity: [drawAccountsView.length, rerenderAccountsView.length,
                            refreshAndRender.length, renderRoute.length] });
""")
    assert result == {"draws": ["skip"], "writes": 0, "arity": [0, 0, 0, 1]}


def test_a_rerender_with_a_changed_account_writes_the_dom_once(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
const first = writes;
rerenderAccountsView();
await advance(10);
out({ first, writes, shown: html.includes('>Work<') });
""")
    assert result == {"first": 1, "writes": 1, "shown": True}


def test_another_route_then_accounts_rebuilds(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
renderSettings = () => '<div>settings</div>';
await renderRoute('settings');
const onSettings = writes;
await renderRoute('accounts');
await advance(10);
out({ onSettings, writes, logRead: take().includes('/api/settings/swap-log?limit=20') });
""")
    # The accounts write after another route reads the swap log again: the
    # page has not drawn it since the route changed.
    assert result == {"onSettings": 1, "writes": 2, "logRead": True}


def test_a_heartbeat_only_change_patches_the_time_and_does_no_dom_write(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
jackedWS.connect();
sockets.forEach((s) => s._serverOpen());
await advance(10);
take();
writes = 0;
const node = timeEls.find((e) => e.dataset.fmt === 'ago');
const beat = now;
sessionRows = [session(beat)];         // only the activity time moved
serverSend({ type: 'sessions_changed', payload: {} });
await advance(10);
const same = timeEls.find((e) => e.dataset.fmt === 'ago');
out({ writes, sameNode: same === node, ts: Number(same.dataset.ts), beat, text: same.textContent,
      fetches: take() });
""")
    assert result["writes"] == 0
    assert result["sameNode"] is True
    assert result["ts"] == result["beat"], "the new activity time is written in place"
    assert result["text"] == " \u00b7 just now"
    assert SESSIONS in result["fetches"]



def test_a_sign_in_prompt_on_an_account_survives_a_rebuild(tmp_path):
    """The one-time code sits on the card. A session event must not wipe it."""
    result = _run(tmp_path, _SETUP + r"""
const slot = document.querySelector('[data-auth-for="1"]');
const code = makeEl(null);
code._text = 'ZX9K-7QWER';
slot.appendChild(code);
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
await advance(10);
const again = document.querySelector('[data-auth-for="1"]');
out({
    had: !!slot,
    kept: !!(again && again.children.includes(code)),
    text: again && again.children[0] && again.children[0]._text,
});
""")
    assert result["had"] is True
    assert result["kept"] is True
    assert result["text"] == "ZX9K-7QWER"


def test_the_menu_rows_lookup_text_and_oauth_banner_survive_a_real_rebuild(tmp_path):
    result = _run(tmp_path, "swapsLast24hCount = 4;\n" + _SETUP + r"""
// The user opened the menu of account 1, typed a session id and has a live
// sign-in banner. The swap log is drawn.
openAccountMenuId = () => '1';
const reopened = [];
openAccountMenuForId = (id) => { reopened.push(id); return true; };
document.getElementById('inp-session-lookup').value = 'abcd12';
const banner = makeEl(null);
document.getElementById('oauth-flow-status').appendChild(banner);
const drawnLog = makeEl(null);
const logBox = document.getElementById('swap-history-container');
logBox.textContent = '';
logBox.appendChild(drawnLog);
take();
// A real change: the account gets a label.
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
await advance(10);
out({
    writes,
    reopened,
    menuRows: ['btn-copy-cmd', 'btn-edit-label', 'btn-reauth', 'btn-authorize-cc', 'btn-toggle', 'btn-delete']
        .every((c) => new RegExp('class="' + c + ' account-menu-item[^>]*data-id="1"').test(html)),
    menuFor: html.includes('data-menu-for="1"'),
    lookup: document.getElementById('inp-session-lookup').value,
    banner: document.getElementById('oauth-flow-status').children.includes(banner),
    log: document.getElementById('swap-history-container').children.includes(drawnLog),
    counter: document.getElementById('auto-swap-24h-counter').textContent,
    swapsLast24h: window.jackedState.swapsLast24h,
    logRead: take().includes('/api/settings/swap-log?limit=20'),
    ago: textOf('ago'),
});
""")
    assert result["writes"] == 1
    assert result["reopened"] == ["1"]
    assert result["menuRows"] is True
    assert result["menuFor"] is True
    assert result["lookup"] == "abcd12"
    assert result["banner"] is True
    assert result["log"] is True, "the drawn swap log moves into the new view"
    assert result["swapsLast24h"] == 4
    assert result["counter"] == "4 swaps / 24h", "the rebuild fills the 24h counter from state"
    assert result["logRead"] is False, "a rebuild reads no log"
    assert result["ago"] == [" \u00b7 5m ago"], "the formatter fills the new time values"



def test_a_rebuild_keeps_the_decision_log_filter_of_its_rows(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
const box = document.getElementById('decision-log-container');
box.dataset.showAll = 'true';
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
await advance(10);
out({ writes, showAll: document.getElementById('decision-log-container').dataset.showAll });
""")
    assert result == {"writes": 1, "showAll": "true"}


def test_an_expanded_account_and_repo_group_survive_a_real_rebuild(tmp_path):
    result = _run(tmp_path, r"""
window.jackedState.sessionGroupByRepo = true;
const usage = { per_model: { fable: { label: 'Fable', utilization: 40, is_active: true } }, binding_model: null };
accountRows = [account({ usage })];
sessionRows = [session(now - 5 * 60000)];
await mount();
// The user opened the details of account 1 and the repo group of its session.
document.querySelector('.account-details[data-details-id="1"]').classList.remove('hidden');
const key = '1:/work/repo';
window.jackedState.expandedRepoGroups.add(key);
document.querySelectorAll('.repo-group-sessions').find((e) => e.dataset.groupKey === key).classList.remove('hidden');
// A real change: the account gets a label.
accountRows = [account({ usage, display_name: 'Work' })];
await loadAccounts();
rerenderAccountsView();
await advance(10);
const details = document.querySelector('.account-details[data-details-id="1"]');
const group = document.querySelectorAll('.repo-group-sessions').find((e) => e.dataset.groupKey === key);
const chevron = document.querySelectorAll('.repo-group-chevron').find((e) => e.dataset.groupKey === key);
const button = document.querySelector('.btn-toggle-details[data-id="1"]');
out({ writes, detailsOpen: !details.classList.contains('hidden'), groupOpen: !group.classList.contains('hidden'),
      chevron: chevron.classList.contains('expanded'), button: button.childNodes[0].textContent,
      groups: [...window.jackedState.expandedRepoGroups] });
""")
    assert result == {"writes": 1, "detailsOpen": True, "groupOpen": True, "chevron": True,
                      "button": "Hide details ", "groups": ["1:/work/repo"]}
