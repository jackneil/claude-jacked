"""A usage patch of an account card keeps the accounts view gate in step.

A usage push patches a card in place (usage-card-patch.js). The gate
(accounts-gate.js) then takes the patched markup as the last write, so a
rerender with the same data does no write. A patch that does not explain
all of the change, or that the gate did not see, still writes. The node
harness is tests/_accounts_gate_harness.py. Skipped when node is not on
PATH.
"""

import shutil

import pytest

from tests._accounts_gate_harness import _SETUP, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


_PATCH_SETUP = _SETUP + r"""
jackedWS.connect();
sockets.forEach((s) => s._serverOpen());
await advance(10);
cards['1'] = fakeCard();               // the card that the patch finds
take();
writes = 0;
const poll = (pct, extra) => serverSend({ type: 'usage_poll_updated',
    payload: { account_id: 1, account_data: Object.assign({ id: 1, cached_usage_5h: pct }, extra || {}) } });
"""


def test_a_usage_patch_then_a_same_data_rerender_does_no_write(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
poll(45);
await advance(10);
rerenderAccountsView();
await advance(10);
const viaPoll = writes;
accountRows = [account({ cached_usage_5h: 55 })];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
rerenderAccountsView();
await advance(10);
out({ viaPoll, writes });
""")
    assert result == {"viaPoll": 0, "writes": 0}


def test_a_usage_patch_draws_the_reset_chip_and_keeps_the_gate_in_step(tmp_path):
    """A spent or granted reset arrives as a usage change. The open page must
    show it, and the next render must not rebuild the view for it."""
    result = _run(tmp_path, _PATCH_SETUP + r"""
const slot = cards['1'].querySelector('[data-reset-credits]');
const chips = [];
for (const available of [2, 0]) {
    accountRows = [account({ reset_credits: { available, next_expires_at: null } })];
    serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
    await advance(10);
    chips.push(slot.replacedBy.markup.replace(/<[^>]+>/g, ''));
}
rerenderAccountsView();
await advance(10);
// The active poll does not carry the resets: the card keeps what it shows.
slot.replacedBy = null;
poll(45);
await advance(10);
out({ chips, writes, pollTouchedIt: slot.replacedBy !== null });
""")
    assert result == {"chips": ["2 resets", ""], "writes": 0, "pollTouchedIt": False}


def test_a_card_with_no_slot_for_the_resets_is_written_by_the_next_render(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
cards['1'] = fakeCard(['resets']);
accountRows = [account({ reset_credits: { available: 2, next_expires_at: null } })];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
rerenderAccountsView();
await advance(10);
out({ writes });
""")
    assert result == {"writes": 1}


def test_a_usage_patch_while_the_gate_is_out_of_step_still_writes(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
// The state changed with no render: the page shows the old label.
accountRows = [account({ display_name: 'Work' })];
await loadAccounts();
poll(45);
await advance(10);
rerenderAccountsView();
await advance(10);
out({ writes, shown: html.includes('>Work<') });
""")
    assert result == {"writes": 1, "shown": True}


def test_a_patch_then_a_refetch_back_to_the_old_values_writes(tmp_path):
    """The page shows the patched 45 %. A full refetch brings back 40 %: the
    render must write, not skip on the old snapshot."""
    result = _run(tmp_path, _PATCH_SETUP + r"""
poll(45);
await advance(10);
accountRows = [account()];             // 40 %, the values before the patch
await loadAccounts();
rerenderAccountsView();
await advance(10);
out({ writes });
""")
    assert result == {"writes": 1}



def test_a_usage_poll_that_also_changes_a_label_does_not_hide_it(tmp_path):
    """The poll payload carries more than usage (display_name, for one). The
    patch draws only the usage parts, so the gate must not take the new
    state's markup: the next accounts_changed writes the label."""
    result = _run(tmp_path, _PATCH_SETUP + r"""
poll(45, { display_name: 'Work' });
await advance(10);
accountRows = [account({ cached_usage_5h: 45, display_name: 'Work' })];
serverSend({ type: 'accounts_changed', payload: {} });
await advance(10);
out({ writes, shown: html.includes('>Work<') });
""")
    assert result == {"writes": 1, "shown": True}


def test_a_bulk_progress_payload_that_changes_validation_writes_on_the_final_render(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
const patches = [];
const realPatch = _usageUpdateCardDOM;
_usageUpdateCardDOM = (card, data) => { const ok = realPatch(card, data); patches.push(ok); return ok; };
window.jackedState._usageRefreshInProgress = true;
const full = account({ cached_usage_5h: 50, validation_status: 'invalid', last_error: 'token revoked' });
serverSend({ type: 'usage_refresh_progress',
             payload: { account_id: 1, status: 'done', account_data: full } });
await advance(10);
window.jackedState._usageRefreshInProgress = false;
accountRows = [full];
await refreshAndRender();              // the final render of the bulk refresh
await advance(10);
out({ writes, patches, shown: html.includes('token revoked') });
""")
    # The patch ran and returned true (it replaced every part it owns), and
    # the final render shows the new status.
    assert result == {"writes": 1, "patches": [True], "shown": True}


def test_a_card_missing_its_usage_container_gets_no_sync(tmp_path):
    result = _run(tmp_path, _PATCH_SETUP + r"""
cards['1'] = fakeCard(['usage']);
poll(45);
await advance(10);
rerenderAccountsView();
await advance(10);
out({ writes });
""")
    assert result == {"writes": 1}, "the patch drew no bars: the next render writes"


def test_a_plan_that_goes_from_an_object_to_null_writes(tmp_path):
    """The patch redraws the plan label only for a plan object, so a plan
    that becomes null is an undrawn change: the next render writes."""
    result = _run(tmp_path, _PATCH_SETUP + r"""
poll(40, { plan: null });
await advance(10);
rerenderAccountsView();
await advance(10);
out({ writes });
""")
    assert result == {"writes": 1}
