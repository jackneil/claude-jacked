"""A credentials change shows its notice only when the page did not expect it.

credentials_changed reads the accounts again and keeps the view. A switch
that the page made itself, or an auto-swap that the server announced, shows
no "Credentials changed" notice (account-push.js). The node harness is
tests/_push_inventory_harness.py. Skipped when node is not on PATH.
"""

import shutil

import pytest

from tests._push_inventory_harness import _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def test_credentials_changed_keeps_the_view_and_does_not_rebuild_the_route(tmp_path):
    """The handler re-renders through rerenderAccountsView (which keeps the
    open menu, the OAuth banner and typed text), not through renderRoute."""
    result = _run(tmp_path, r"""
await openSocket();
let routes = 0;
const realRender = renderRoute;
renderRoute = (...a) => { routes++; return realRender(...a); };
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ routes, rebuilds });
""")
    assert result == {"routes": 0, "rebuilds": 1}



def test_the_page_own_switch_shows_no_credentials_notice(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
await requestSwitch(1, 'a@example.test', { actionId: 'a', operationId: 'o', pageSessionId: 'p' });
toasts.children = [];
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ toasts: toasts.children.length, rebuilds });
""")
    assert result["toasts"] == 0
    assert result["rebuilds"] == 1


def test_an_auto_swap_then_credentials_changed_shows_no_notice(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
serverSend({ type: 'auto_swap_triggered', payload: { to_account_id: 1, to_label: 'A' } });
await advance(10);
toasts.children = [];
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ toasts: toasts.children.length });
""")
    assert result == {"toasts": 0}


def test_an_unexpected_credentials_change_shows_the_notice(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();                    // the page shows account 1
// A switch to account 3 was expected; the credential moved to account 2.
noteExpectedCredential(3);
activeAccount = 2;
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
const wrongTarget = toasts.children.length;
toasts.children = [];
// The page's own switch back to account 1, but the change lands after 30 s.
noteExpectedCredential(1);
activeAccount = 1;
await advanceLive(31000);
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ wrongTarget, late: toasts.children.length });
""")
    assert result == {"wrongTarget": 1, "late": 1}



def test_a_credentials_change_before_the_switch_answers_shows_no_notice(tmp_path):
    """The observer can send credentials_changed between the commit and the
    HTTP response: the page notes its target before it asks."""
    result = _run(tmp_path, r"""
await openSocket();
let release;
holdUse = new Promise((resolve) => { release = resolve; });
const switching = requestSwitch(1, 'a@example.test',
    { actionId: 'a', operationId: 'o', pageSessionId: 'p' });
await advance(10);
toasts.children = [];
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
const beforeAnswer = toasts.children.length;
release();
await switching;
out({ beforeAnswer });
""")
    assert result == {"beforeAnswer": 0}


def test_a_state_only_change_of_the_same_account_shows_no_notice(tmp_path):
    """The identity key holds the resolver state and the selected account
    too. A change of only those (the observer sees the same account) is not
    a new credential."""
    result = _run(tmp_path, r"""
await openSocket();
toasts.children = [];
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ toasts: toasts.children.length, fetched: take().includes('/api/auth/active-credential') });
""")
    assert result == {"toasts": 0, "fetched": True}


def test_a_transient_resolver_failure_shows_no_notice(tmp_path):
    """RESOLVED, then UNUSABLE for one pass, then RESOLVED to the same
    account: two events, and the credential did not move."""
    result = _run(tmp_path, r"""
await openSocket();
toasts.children = [];
activeAccount = null;
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
const unusable = toasts.children.length;
activeAccount = 1;
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ unusable, back: toasts.children.length });
""")
    assert result == {"unusable": 0, "back": 0}


def test_a_move_through_an_unresolved_state_to_another_account_shows_the_notice(tmp_path):
    result = _run(tmp_path, r"""
await openSocket();
toasts.children = [];
activeAccount = null;
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
activeAccount = 2;
serverSend({ type: 'credentials_changed', payload: {} });
await advance(10);
out({ toasts: toasts.children.length });
""")
    assert result == {"toasts": 1}
