"""A usage push patches the account cards in place and rebuilds only when it must.

A usage poll update and an accounts_usage_changed event patch each listed
card (usage-card-patch.js) with no rebuild of the view. A change that adds or
removes a part that the patch does not draw (a block badge, the details
section) rebuilds the view. The node harness is
tests/_push_inventory_harness.py. Skipped when node is not on PATH.
"""

import shutil

import pytest

from tests._push_inventory_harness import ACCOUNTS, _deliver, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def test_a_usage_poll_update_patches_in_place_with_no_fetch(tmp_path):
    result = _deliver(
        tmp_path, "usage_poll_updated",
        {"account_id": 1, "account_data": {"id": 1, "cached_usage_5h": 10}},
    )
    assert result == {"fetches": [], "rebuilds": 0}



_USAGE_SETUP = r"""
await openSocket();
accountRows = [{ id: 1, cached_usage_5h: 20, usage: { per_model: {} } },
               { id: 2, cached_usage_5h: 5, usage: { per_model: {} } }];
await loadAccounts();
cards['1'] = makeEl(null);
cards['2'] = makeEl(null);
const patched = [];
_usageUpdateCardDOM = (card, acct) => { patched.push([acct.id, acct.cached_usage_5h]); };
take();
rebuilds = 0;
"""


def test_a_usage_only_event_fetches_once_and_patches_with_no_rebuild(tmp_path):
    result = _run(tmp_path, _USAGE_SETUP + r"""
accountRows = [{ id: 1, cached_usage_5h: 55, usage: { per_model: {} } },
               { id: 2, cached_usage_5h: 5, usage: { per_model: {} } }];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
out({ fetches: take(), rebuilds, patched });
""")
    assert result == {"fetches": [ACCOUNTS], "rebuilds": 0, "patched": [[1, 55]]}


def test_a_usage_change_that_adds_a_block_badge_rebuilds(tmp_path):
    """The usage block badge is outside the in-place patch: the card rebuilds."""
    result = _run(tmp_path, _USAGE_SETUP + r"""
global.renderUsageBlockBadge = (a) => (a.usage_block ? 'blocked' : '');
renderUsageBlockBadge = global.renderUsageBlockBadge;
accountRows = [{ id: 1, cached_usage_5h: 100, usage_block: { reason: 'limit_reached' },
                 usage: { per_model: {} } },
               { id: 2, cached_usage_5h: 5, usage: { per_model: {} } }];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
out({ rebuilds, patched });
""")
    assert result == {"rebuilds": 1, "patched": []}



@pytest.mark.parametrize(
    "before, after",
    [
        ("{ per_model: { opus: { utilization: 10 } } }", "{ per_model: {} }"),
        ("{ per_model: {} }", "{ per_model: { opus: { utilization: 10 } } }"),
        ("{ per_model: {}, extra_usage: { is_enabled: false } }",
         "{ per_model: {}, extra_usage: { is_enabled: true } }"),
        ("{ per_model: {}, extra_usage: { is_enabled: true } }",
         "{ per_model: {}, extra_usage: { is_enabled: false } }"),
    ],
    ids=["per-model-empties", "per-model-returns", "extra-usage-on", "extra-usage-off"],
)
def test_a_usage_change_that_adds_or_removes_the_details_rebuilds(tmp_path, before, after):
    result = _run(tmp_path, _USAGE_SETUP + f"""
accountRows = [{{ id: 1, cached_usage_5h: 20, usage: {before} }}];
await loadAccounts();
rebuilds = 0;
accountRows = [{{ id: 1, cached_usage_5h: 30, usage: {after} }}];
serverSend({{ type: 'accounts_usage_changed', payload: {{ account_ids: [1] }} }});
await advance(10);
out({{ rebuilds, patched }});
""")
    assert result == {"rebuilds": 1, "patched": []}


def test_a_usage_change_patches_the_per_model_list_and_keeps_it_open(tmp_path):
    result = _run(tmp_path, _USAGE_SETUP + r"""
global.renderPerModelBars = (u) => 'models:' + u.per_model.opus.utilization;
global.renderExtraUsageCredits = () => '';
const details = makeEl(null);
details.expanded = true;          // the user opened the section
details.innerHTML = 'models:10';
cards['1'].querySelector = (sel) =>
    (sel === '.account-details[data-details-id="1"]' ? details : null);
accountRows = [{ id: 1, cached_usage_5h: 20, usage: { per_model: { opus: { utilization: 10 } } } }];
await loadAccounts();
rebuilds = 0;
accountRows = [{ id: 1, cached_usage_5h: 30, usage: { per_model: { opus: { utilization: 40 } } } }];
serverSend({ type: 'accounts_usage_changed', payload: { account_ids: [1] } });
await advance(10);
const node = cards['1'].querySelector('.account-details[data-details-id="1"]');
out({ rebuilds, patched, html: details.innerHTML, sameNode: node === details,
      open: details.expanded });
""")
    assert result == {"rebuilds": 0, "patched": [[1, 30]], "html": "models:40",
                      "sameNode": True, "open": True}
