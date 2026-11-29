"""The next-check countdown of the cache age line before the first poll broadcast.

renderCacheAge (accounts.js) counts down to the next usage check of the
active account. Before the first active-poll broadcast it counts down from
the backend default and shows no tier; after it, the broadcast interval and
tier win. The harness is in test_web_js_plan_windows.py. Skipped when node
is not on PATH.
"""

import json
import re
import shutil

import pytest

from tests.unit.test_web_js_plan_windows import _CARD_FILES, _now, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


# ---------------------------------------------------------------------------
# Next-check countdown before the first active-poll broadcast
# ---------------------------------------------------------------------------


class TestCacheAgeFallback:
    def _age(self, tmp_path, acct):
        return _run(tmp_path, _CARD_FILES, f"""
window.jackedState.swapSettings = {{ auto_swap_enabled: true }};
window.jackedState.activeCredentialAccountId = 1;
const a = {json.dumps(acct)};
window.jackedState.accounts = [a];
// The countdown is a time value: fill its text as formatTimeElements() does.
const html = renderCacheAge(a.usage_cached_at, 1).replace(
    /(<span[^>]*data-ts="([^"]*)" data-fmt="countdown"([^>]*)>)<[/]span>/,
    (all, open, ts, rest) => {{
        const attr = (n) => {{ const m = new RegExp('data-' + n + '="([^"]*)"').exec(rest); return m ? m[1] : ''; }};
        return open + timeValueText('countdown', Number(ts), Date.now(),
            {{ interval: attr('interval'), tier: attr('tier') }}) + '</span>';
    }});
out(html);
""")

    def test_no_broadcast_yet_counts_down_from_the_default_without_a_tier(self, tmp_path):
        """A 5h value of 95 used to read "(critical)" on a guess."""
        html = self._age(tmp_path, {"id": 1, "usage_cached_at": _now() - 60, "cached_usage_5h": 95})
        m = re.search(r"data-next-check[^>]*>(\d+)s([^<]*)<", html)
        assert m, html
        assert 230 <= int(m.group(1)) <= 240
        assert m.group(2) == ""
        assert "critical" not in html and "idle" not in html

    def test_broadcast_interval_and_tier_win(self, tmp_path):
        html = self._age(tmp_path, {"id": 1, "usage_cached_at": _now() - 60, "cached_usage_5h": 5,
                                    "_poll_interval": 180, "_poll_tier": "critical"})
        m = re.search(r"data-next-check[^>]*>(\d+)s \(critical\)<", html)
        assert m, html
        assert 110 <= int(m.group(1)) <= 120
