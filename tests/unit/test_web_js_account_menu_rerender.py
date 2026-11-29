"""The open account menu survives a rerender of the accounts view.

A push event or a poll rerenders the accounts view through the gate
(app.js, accounts-gate.js). An open menu stays open on the new card, a menu
of a removed account opens nothing, and no menu is left open on a detached
list. The menu harness is in test_web_js_account_menu.py. Skipped when node
is not on PATH.
"""

import json
import shutil

import pytest

from tests.unit.test_web_js_account_menu import _TWO_CARDS, APP_JS, _run_behavior

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


# Loads the REAL rerenderAccountsView (app.js, accounts-gate.js) on top of the behavior harness,
# so the open-menu save/restore is exercised end to end rather than re-implemented
# in the test. #content's innerHTML setter stands in for the browser's HTML parse:
# it throws the old cards away and mounts fresh ones for whatever accounts are in
# state, which is precisely what makes the open menu's node detached.
_RERENDER_HARNESS = r"""
eval(__APP_JS__.map((p) => require('fs').readFileSync(p, 'utf8')).join('\n;\n'));

const content = __makeEl('div');
content.id = 'content';
__body.appendChild(content);

let cards = {};
let list = null;
let renders = 0;

function mountCards() {
    renders++;
    content.children.length = 0;
    cards = {};
    list = __makeEl('div');
    list.id = 'accounts-list';
    content.appendChild(list);
    for (const acct of window.jackedState.accounts) {
        const c = __buildCard(acct.id);
        cards[acct.id] = c;
        list.appendChild(c.card);
    }
}
Object.defineProperty(content, 'innerHTML', {
    get: () => '',
    set: () => { mountCards(); },
});

// Each call returns new markup, so each rerenderAccountsView() passes the
// gate and rebuilds (the gate is in test_web_js_accounts_rerender_gate.py).
let __renderSeq = 0;
global.renderAccounts = () => '<accounts n="' + (++__renderSeq) + '"/>';
// The boundary timer is a real setTimeout here (up to local midnight): it
// would keep node alive. The gate test drives it with a fake clock.
armAccountsBoundaryTimer = () => {};
window.jackedState.activeRoute = 'accounts';
window.jackedState.expandedRepoGroups = new Set();
window.jackedState.accounts = [{ id: 1 }, { id: 2 }];

mountCards();
bindAccountEvents();
const isOpen = (c) => !!c && !c.menu.classList.contains('hidden');
const anyOpen = () => Object.keys(cards).some(k => isOpen(cards[k]));
const anyRaised = () => Object.keys(cards).some(k => cards[k].card.classList.contains('menu-open'));
"""


def _run_rerender(tmp_path, snippet):
    return _run_behavior(
        tmp_path, _RERENDER_HARNESS.replace("__APP_JS__", json.dumps([str(APP_JS), str(APP_JS.with_name("accounts-gate.js"))])) + snippet
    )


class TestMenuBehavior:
    def test_open_menu_survives_a_background_rerender(self, tmp_path):
        """A websocket sessions_changed event must not close the menu.

        rerenderAccountsView() already saves and restores every other piece of
        transient UI state across the innerHTML swap (expanded details, repo
        groups, the lookup input, the live OAuth banner). The open menu joins
        that list: a Claude Code session starting or stopping fires this render,
        and the menu used to vanish under the user's pointer with no action of
        their own.
        """
        result = _run_rerender(tmp_path, r"""
__click(list, cards[1].kebab);
const openBefore = isOpen(cards[1]);
const rendersBefore = renders;
const oldCard = cards[1];

rerenderAccountsView();          // the websocket-driven background re-render

out({ openBefore, rerendered: renders === rendersBefore + 1,
      freshNode: cards[1] !== oldCard,
      stillOpen: isOpen(cards[1]),
      raised: cards[1].card.classList.contains('menu-open'),
      expanded: cards[1].kebab.getAttribute('aria-expanded'),
      otherClosed: !isOpen(cards[2]) });
""")
        assert result["openBefore"] is True
        assert result["rerendered"] is True, "the harness must actually rebuild the cards"
        assert result["freshNode"] is True, "the restore must target the NEW node, not the detached one"
        assert result["stillOpen"] is True, "the open menu must survive a background re-render"
        assert result["raised"] is True, "the restored card keeps its raised stacking context"
        assert result["expanded"] == "true"
        assert result["otherClosed"] is True, "only the saved account's menu re-opens"

    def test_rerender_after_the_account_is_gone_opens_nothing_and_does_not_throw(self, tmp_path):
        result = _run_rerender(tmp_path, r"""
__click(list, cards[1].kebab);
const openBefore = isOpen(cards[1]);

// The account is deleted (or filtered out) between renders.
window.jackedState.accounts = [{ id: 2 }];
let threw = null;
try { rerenderAccountsView(); } catch (e) { threw = String(e && e.message || e); }

out({ openBefore, threw, gone: cards[1] === undefined,
      anyOpen: anyOpen(), anyRaised: anyRaised(),
      tracked: openAccountMenuId() });
""")
        assert result["openBefore"] is True
        assert result["threw"] is None, "a vanished account must not throw during restore"
        assert result["gone"] is True
        assert result["anyOpen"] is False, "no menu may be left open"
        assert result["anyRaised"] is False, "no card may keep the raised z-index"
        assert result["tracked"] is None

    def test_rerender_with_no_menu_open_leaves_every_menu_closed(self, tmp_path):
        result = _run_rerender(tmp_path, r"""
rerenderAccountsView();
out({ anyOpen: anyOpen(), tracked: openAccountMenuId() });
""")
        assert result == {"anyOpen": False, "tracked": None}

    def test_rerender_cannot_leave_a_menu_stuck_open(self, tmp_path):
        # The accounts list re-renders on polling: bindAccountEvents() runs
        # again against a brand-new #accounts-list. A menu open on the OLD
        # (detached) list must not linger as open state, and the document
        # listeners must not stack up render after render.
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
__click(list, a.kebab);
const openBefore = isOpen(a);
const docClicksBefore = (__docListeners['click'] || []).length;

// Re-render: the old list is replaced wholesale
list.remove();
const list2 = __makeEl('div');
list2.id = 'accounts-list';
__body.appendChild(list2);
const c = __buildCard(3);
list2.appendChild(c.card);
bindAccountEvents();
const docClicksAfter = (__docListeners['click'] || []).length;

// The fresh list's kebab still works, and the stale menu is not tracked
__click(list2, c.kebab);
const freshOpen = !c.menu.classList.contains('hidden');
__click(list2, c.kebab);
out({ openBefore, docClicksBefore, docClicksAfter, freshOpen,
      freshClosed: c.menu.classList.contains('hidden') });
""")
        assert result["openBefore"] is True
        assert result["docClicksBefore"] == result["docClicksAfter"] == 1, (
            "document-level listeners must be bound exactly once, not per render"
        )
        assert result["freshOpen"] is True
        assert result["freshClosed"] is True
