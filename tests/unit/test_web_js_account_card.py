"""The compact account card: two text rows, then the bars of the windows the plan has.

Row 1 says who the account is (the email, the organization, a typed label) and
holds its tokens and actions, with the refresh button beside the menu, so it is in
the same place on every card. Row 2 holds the subscription, the Codex usage resets,
the usage age and "Details". The node harness is
tests/_accounts_gate_harness.py, which loads the real scripts. Skipped when
node is not on PATH.
"""

import json
import re
import shutil

import pytest

from tests._accounts_gate_harness import _run
from tests.unit.test_web_js_account_menu import WEB

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

EMAIL = "a@example.test"
ABSENT_5H = {
    "five_hour": {"state": "absent", "seconds": 18000, "note": "No 5-hour limit."},
    "seven_day": {"state": "present", "seconds": 604800},
}
DETAILS = {"per_model": {"fable": {"label": "Fable", "utilization": 40}}, "binding_model": None}


def _card(tmp_path, **over):
    return _run(tmp_path, f"out({{ html: renderAccountCard(account({json.dumps(over)}), 0, 2, []) }});")["html"]


def _text(html, cls):
    """The text of each span with the class."""
    return re.findall(rf'<span class="{cls}[ "][^>]*>([^<]*)</span>', html)


@pytest.mark.parametrize("org, tag", [
    (f"{EMAIL}'s Organization", ["Personal"]),
    (f"{EMAIL}\u2019s Organization", ["Personal"]),
    ("Northwind Labs", ["Northwind Labs"]),
    # Another person's organization is not this account's personal one.
    ("b@example.test's Organization", ["b@example.test's Organization"]),
    (EMAIL.upper(), []),  # only the email again
    (None, []),
])
def test_a_claude_card_names_its_organization_with_no_other_account_to_compare(tmp_path, org, tag):
    html = _card(tmp_path, organization_name=org)
    assert _text(html, "account-email") == [EMAIL]
    assert _text(html, "account-org") == tag


@pytest.mark.parametrize("fields, label", [
    ({"display_name": "Alex", "custom_label": None}, []),        # the name of the provider profile
    ({"display_name": "Work", "custom_label": "Work"}, ["Work"]),
    ({"display_name": "Work"}, ["Work"]),                        # an older server sends no custom_label
    ({"display_name": EMAIL}, []),
    ({"custom_label": EMAIL.upper()}, []),
])
def test_the_title_stays_the_email_and_only_a_typed_label_shows(tmp_path, fields, label):
    html = _card(tmp_path, **fields)
    assert _text(html, "account-email") == [EMAIL]
    assert _text(html, "account-secondary") == label
    assert (">Rename<" in html) is bool(label)
    assert f'data-label="{label[0] if label else ""}"' in html, "the rename dialog starts with the same label"


def test_the_two_rows_hold_their_parts_in_order(tmp_path):
    html = _card(tmp_path, organization_name="Northwind", custom_label="Work", has_extra_usage=True, usage=DETAILS,
                 last_error="Refresh token expired.", consecutive_failures=1,
                 reset_credits={"available": 1, "next_expires_at": None})
    parts = ["btn-priority-up", "account-head", "provider-badge", "status-dot", "account-email", "account-org",
             "account-secondary", "badge badge-", 'pill-label">Usage<', 'pill-label">CC<', "Extra Usage", "account-actions",
             "btn-refresh-single", "btn-account-menu", 'class="account-plan"', "data-plan-label", "reset-chip",
             "data-cache-age", "btn-toggle-details", "account-error", "data-auth-for", "data-usage-container",
             'class="account-details']
    places = [html.index(part) for part in parts]
    assert places == sorted(places), list(zip(parts, places))


def test_the_refresh_status_takes_no_room_in_the_card():
    """In the flow, it pushed the card and all the cards below it down 27 px at
    each click, so the refresh buttons moved away from the pointer."""
    css = (WEB / "css" / "style.css").read_text(encoding="utf-8")
    rule = re.search(r"^\.usage-status-overlay \{(.*?)\}", css, re.S | re.M).group(1)
    assert "position: absolute;" in rule
    assert re.search(r"^\.provider-card \{[^}]*position: relative;", css, re.M), "the card is what it is placed against"


def test_a_window_that_the_plan_does_not_have_draws_no_row(tmp_path):
    """Its hidden element stays: the patch replaces the first two children of the bars by position."""
    html = _card(tmp_path, windows=ABSENT_5H, cached_usage_5h=None, cached_5h_resets_at=None)
    assert "5h limit" not in html and ">none<" not in html
    assert re.search(r"<div data-usage-container>\s*<div hidden></div>\s*<div[^>]*>\s*<span[^>]*>7d limit</span>", html)


def test_a_window_with_no_reading_keeps_its_row(tmp_path):
    """Only a window that the plan does not have goes away. One that the
    provider did not report is a gap in the data, and the card says so."""
    html = _card(tmp_path, provider="codex", cached_usage_5h=None, cached_5h_resets_at=None)
    assert "5h limit" in html and ">not reported</span>" in html


@pytest.mark.parametrize("credits, chip", [
    ({"available": 2, "next_expires_at": "2027-01-03T12:00:00+00:00"}, ["2 resets \u00b7 exp Jan 3"]),
    ({"available": 1, "next_expires_at": None}, ["1 reset"]),
    ({"available": 1, "next_expires_at": "garbage"}, ["1 reset"]),
    ({"available": 2, "next_expires_at": "2026-11-26T14:59:59+00:00"}, []),  # a second before the page clock
    ({"available": 0, "next_expires_at": None}, []),
    ({"available": None, "next_expires_at": None}, []),
    (None, []),
])
def test_the_reset_chip_shows_only_a_count_above_zero(tmp_path, credits, chip):
    html = _card(tmp_path, provider="codex", reset_credits=credits)
    assert _text(html, "reset-chip") == chip
    assert html.count("data-reset-credits") == 1, "the slot is always there for the live patch"


def test_a_card_with_nothing_more_to_show_has_no_details_button(tmp_path):
    assert "btn-toggle-details" not in _card(tmp_path)
    html = _card(tmp_path, usage=DETAILS)
    target = re.search(r'aria-expanded="false" aria-controls="([^"]+)"', html).group(1)
    assert f'id="{target}"' in html


def test_the_usage_page_address_comes_from_the_catalog_and_is_read_once(tmp_path):
    result = _run(tmp_path, r"""
const answers = [new Error('offline'), {}, { providers: [
    { id: 'claude', usage_url: 'https://claude.example/usage' },
    { id: 'antigravity', usage_url: null },
    { id: 'grok', usage_url: 'javascript:alert(1)' },
] }];
let reads = 0;
global.fetch = async (path) => {
    if (path !== '/api/providers') throw new Error('unexpected ' + path);
    const a = answers[Math.min(reads++, answers.length - 1)];
    if (a instanceof Error) throw a;
    return { ok: true, status: 200, json: async () => a };
};
await loadProviderCatalog();                                       // fails
const afterFailure = providerUsageUrl('claude');
await loadProviderCatalog();                                       // an answer with no list
await Promise.all([loadProviderCatalog(), loadProviderCatalog()]); // one read for both
await loadProviderCatalog();                                       // cached
out({ reads, afterFailure, urls: ['claude', 'Claude', undefined, 'antigravity', 'grok', 'other'].map(providerUsageUrl) });
""", errors=("Failed to load the provider catalog",))
    url = "https://claude.example/usage"
    assert result == {"reads": 3, "afterFailure": "", "urls": [url, url, url, "", "", ""]}
