"""The accounts view renders through the gate at each time boundary.

One timer renders the view through the gate (accounts-gate.js) at the next
time boundary: a session fade time, a token threshold, the end of an
auto-swap pause, a reset, and local midnight. The timer stops while the page
is hidden. The elapsed ("now") marker moves with the clock and is not a
markup change. The node harness is tests/_accounts_gate_harness.py. Skipped
when node is not on PATH.
"""

import shutil

import pytest

from tests._accounts_gate_harness import _SETUP, _run

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


_FADE_SETUP = r"""
accountRows = [account()];
sessionRows = [session(now - 50 * 60000)];   // fades 10 minutes from now
await mount();
"""


def test_at_a_fade_time_the_page_refetches_and_keeps_a_live_session(tmp_path):
    result = _run(tmp_path, _FADE_SETUP + r"""
// The session had new activity with no event; the server still returns it.
sessionRows = [session(now + 9 * 60000)];
await advance(9 * 60000 + 59000);
const early = take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
await advance(2000);                   // the fade time passes
const atFade = take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
const kept = timeEls.filter((e) => e.dataset.fmt === 'ago').length;
out({ early, atFade, writes, kept, text: textOf('ago') });
""")
    assert result["early"] == 0, "no read before the fade time"
    assert result["atFade"] == 1
    assert result["kept"] == 1, "the live session stays"
    assert result["writes"] == 0, "same markup: the time is patched in place"
    assert result["text"] == [" \u00b7 1m ago"]


def test_at_a_fade_time_an_idle_session_leaves_the_view(tmp_path):
    result = _run(tmp_path, _FADE_SETUP + r"""
// The server leaves the session out from its fade time on.
sessionRows = [];
await advance(9 * 60000);
const before = { writes, shown: html.includes('abcd1234') };
await advance(2 * 60000);
out({ before, writes, shown: html.includes('abcd1234'),
      reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length });
""")
    assert result["before"] == {"writes": 0, "shown": True}, "the page never drops it from its own copy"
    assert result["writes"] == 1
    assert result["shown"] is False
    assert result["reads"] == 1


def test_a_token_expiry_threshold_changes_the_status_once(tmp_path):
    result = _run(tmp_path, r"""
// An API-key token that reaches its one-hour warning in 5 minutes.
accountRows = [account({ expires_at: Math.floor(now / 1000) + 3600 + 300,
                         expires_in_seconds: 3600 + 300 })];
await mount();
const before = { valid: html.includes('status-dot valid'), yellow: html.includes('filled yellow') };
await advance(4 * 60000);
const early = writes;
await advance(2 * 60000);              // the threshold passes
const after = { warning: html.includes('status-dot warning'), yellow: html.includes('filled yellow') };
const atThreshold = writes;
await advance(10 * 60000);
out({ before, early, after, atThreshold, writes });
""")
    assert result["before"] == {"valid": True, "yellow": False}
    assert result["early"] == 0
    assert result["after"] == {"warning": True, "yellow": True}
    assert result["atThreshold"] == 1
    assert result["writes"] == 1, "the status changes once"


def test_a_cc_token_with_no_refresh_token_changes_at_its_warning_and_at_its_expiry(tmp_path):
    """The CC branch of accountTokenClock (utils.js), the copy of the server
    rule in routes/auth.py: a CC access token with no CC refresh token and no
    primary refresh token needs auth from cc_expires_at on. Both of its
    thresholds are boundaries, and nothing writes between them."""
    result = _run(tmp_path, r"""
const ccAt = Math.floor(now / 1000) + 3600 + 300;      // warning in 5 minutes
accountRows = [account({ expires_at: Math.floor(now / 1000) + 10 * 86400, expires_in_seconds: 10 * 86400,
                         has_cc_refresh_token: false, cc_expires_at: ccAt })];
await mount();
const before = { valid: html.includes('status-dot valid'), needsAuth: html.includes('Re-auth') };
await advance(6 * 60000);              // the CC warning threshold passes
const atWarning = writes;
const warning = html.includes('status-dot warning');
await advance(58 * 60000);             // still before cc_expires_at
const between = writes - atWarning;
await advance(2 * 60000);              // cc_expires_at passes
out({ before, atWarning, warning, between, atExpiry: writes - atWarning - between,
      clock: accountTokenClock(window.jackedState.accounts[0]).ccNeedsAuth });
""")
    assert result["before"]["valid"] is True
    assert result["atWarning"] == 1 and result["warning"] is True
    assert result["between"] == 0, "no write between the two thresholds"
    assert result["atExpiry"] == 1, "cc_expires_at changes the CC pill once"
    assert result["clock"] is True, "the CC token needs auth from cc_expires_at on"


@pytest.mark.parametrize("left, chip", [
    # The second reset is still there: the server says so.
    ("{ available: 1, next_expires_at: iso(now + 5 * DAY) }", ["1 reset \u00b7 exp Dec 1"]),
    # The clock of this page runs ahead: the server still counts both.
    ("accountRows[0].reset_credits", []),
])
def test_an_expired_reset_reads_the_accounts_once_and_shows_what_is_left(tmp_path, left, chip):
    """No event comes at that time: without a boundary the page offers a
    usage reset that is gone, and without the read it hides the other one."""
    result = _run(tmp_path, r"""
accountRows = [account({ reset_credits: { available: 2, next_expires_at: iso(now + 10 * 60000) } })];
await mount();
const chips = () => [...html.matchAll(/class="reset-chip[^>]*>([^<]*)</g)].map((m) => m[1]);
const reads = () => take().filter((p) => p.startsWith('/api/auth/accounts?')).length;
const before = chips().length;
accountRows = [account({ reset_credits: __LEFT__ })];   // what the server answers from now on
await advance(9 * 60000);
const early = [writes, reads()];
await advance(4 * 60000);              // the expiry passes
out({ before, early, late: [writes, reads()], chips: chips() });
""".replace("__LEFT__", left))
    assert result == {"before": 1, "early": [0, 0], "late": [1, 1], "chips": chip}


def test_midnight_changes_the_reset_text(tmp_path):
    # 23:50 local time on the start day.
    start = "(() => { const d = new Date(2026, 10, 26, 23, 50, 0, 0); return d.getTime(); })()"
    result = _run(tmp_path, r"""
const reset = new Date(2026, 10, 27, 10, 0, 0, 0).getTime();   // tomorrow 10:00 local
accountRows = [account({ cached_usage_5h: null, cached_5h_resets_at: null,
                         cached_7d_resets_at: iso(reset),
                         usage_cached_at: Math.floor(now / 1000) - 60 })];
await mount();
const time = new Date(reset).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
const sameDay = '>resets ' + time + '</span>';
const before = html.includes(sameDay);
await advance(5 * 60000);
const early = writes;
await advance(10 * 60000);             // local midnight passes
out({ before, early, writes, after: html.includes(sameDay) });
""", start=start)
    assert result["before"] is False, "before midnight the text carries the date"
    assert result["early"] == 0
    assert result["writes"] == 1
    assert result["after"] is True, "after midnight the reset is today: the time only"



def test_the_boundary_timer_does_not_run_while_the_page_is_hidden(tmp_path):
    result = _run(tmp_path, _FADE_SETUP + r"""
sessionRows = [];
document.visibilityState = 'hidden';
(docListeners.visibilitychange || []).forEach((fn) => fn());
await advance(20 * 60000);             // the fade time passes while hidden
const hidden = { reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length,
                 writes, shown: html.includes('abcd1234') };
// An account action is in flight: the visibility handler reads no data, so
// only the boundary timer can bring the view up to date.
window.jackedState._accountActionInFlight = true;
document.visibilityState = 'visible';
(docListeners.visibilitychange || []).forEach((fn) => fn());
await advance(2000);
out({ hidden, reads: take().filter((p) => p === '/api/auth/session-states?staleness=60').length,
      shown: html.includes('abcd1234') });
""")
    assert result["hidden"] == {"reads": 0, "writes": 0, "shown": True}
    assert result["reads"] == 1, "a fade time that passed while hidden is read at once"
    assert result["shown"] is False


def test_a_session_the_server_still_returns_is_read_again_after_a_wait(tmp_path):
    """At its fade time the server can still return a session (a remote
    page's clock can run ahead). The page asks again after a minute, not in
    a loop."""
    result = _run(tmp_path, _FADE_SETUP + r"""
await advance(10 * 60000 + 2000);      // the fade time passes; the server keeps it
const atFade = take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
await advance(50000);
const soon = take().filter((p) => p === '/api/auth/session-states?staleness=60').length;
sessionRows = [];
await advance(20000);
out({ atFade, soon, later: take().filter((p) => p === '/api/auth/session-states?staleness=60').length,
      shown: html.includes('abcd1234') });
""")
    assert result["atFade"] == 1
    assert result["soon"] == 0
    assert result["later"] == 1
    assert result["shown"] is False



def test_an_auto_swap_pause_counts_down_with_no_write_and_ends_once(tmp_path):
    result = _run(tmp_path, r"""
accountRows = [account()];
swapSettings = { auto_swap_enabled: true, auto_swap_paused_until: iso(now + 12 * 60000) };
await mount();
const first = textOf('pause-left');
await advance(5 * 60000);
const later = textOf('pause-left');
const during = writes;
await advance(8 * 60000);              // the pause ends
out({ first, later, during, writes, paused: html.includes('Paused:') });
""")
    assert result["first"] == ["12m"]
    assert result["later"] == ["7m"]
    assert result["during"] == 0
    assert result["writes"] == 1
    assert result["paused"] is False


def test_two_renders_60_s_apart_skip_the_write_and_move_the_marker(tmp_path):
    result = _run(tmp_path, _SETUP + r"""
const markers = () => timeEls.filter((e) => e.dataset.fmt === 'elapsed');
const before = markers().map((e) => e.style.left);
const nodes = markers();
await advance(60000);
rerenderAccountsView();
await advance(10);
out({ writes, before, after: markers().map((e) => e.style.left),
      sameNodes: markers().every((e, i) => e === nodes[i]) });
""")
    assert result["writes"] == 0
    assert result["sameNodes"] is True
    # The 5h marker moves 1 minute of 300 (0.3 %); the 7d marker less than 0.1 %.
    assert result["after"][0] != result["before"][0]
    assert float(result["after"][0].rstrip("%")) == pytest.approx(
        float(result["before"][0].rstrip("%")) + 100 / 300, abs=0.11)


def test_the_formatter_moves_the_marker_with_the_render_math(tmp_path):
    """The left offset the formatter writes equals the one a fresh render
    draws, at each moment, and the marker hides after the reset passes."""
    result = _run(tmp_path, _SETUP + r"""
const resetMs = new Date(window.jackedState.accounts[0].cached_5h_resets_at).getTime();
const el = timeEls.find((e) => e.dataset.fmt === 'elapsed');
const pairs = [];
for (const back of [4 * 3600000, 3600000, 61000, 1000]) {
    const t = resetMs - back;
    formatTimeElements(content, t);
    const drawn = renderUsageBar(40, iso(resetMs), computeElapsedFraction(iso(resetMs), 18000, t), '5h limit',
                                 { windowSeconds: 18000 });
    pairs.push([el.style.left, /style="left: ([^"]*)"/.exec(drawn)[1], el.style.display || '']);
}
formatTimeElements(content, resetMs + 10);
out({ pairs, after: el.style.display });
""")
    for formatted, drawn, display in result["pairs"]:
        assert formatted == drawn
        assert display == ""
    assert result["after"] == "none", "after the reset the render draws no marker"


def test_the_gate_blanks_only_the_dashboard_marker_offset(tmp_path):
    result = _run(tmp_path, r"""
const compact = renderUsageBar(40, iso(now + 3600000), 0.8, '5h', { compact: true, windowSeconds: 18000 });
const dash = renderUsageBar(40, iso(now + 3600000), 0.8, '5h limit', { windowSeconds: 18000 });
const other = '<div class="elapsed-marker" style="left: 12.0%"></div>';
out({ compactSame: accountsCompareKey(compact) === compact,
      otherSame: accountsCompareKey(other) === other,
      dashBlank: /class="elapsed-marker" style="left: " data-ts="" data-fmt="elapsed"/.test(accountsCompareKey(dash)),
      compactHasTs: compact.includes('data-ts') });
""")
    assert result == {"compactSame": True, "otherSame": True, "dashBlank": True, "compactHasTs": False}



def test_a_failed_session_read_at_a_fade_time_sets_the_timer_again(tmp_path):
    result = _run(tmp_path, _FADE_SETUP + r"""
let reads = 0;
loadActiveSessions = async () => { reads++; throw new Error('read failed'); };
await advance(10 * 60000 + 2000);      // the fade time: the read fails
const atFade = reads;
await advance(61000);                  // the timer is still alive: it asks again
out({ atFade, reads });
""", errors=("read failed", "read failed"))
    assert result["atFade"] == 1
    assert result["reads"] == 2


def test_the_timer_fires_once_during_a_bulk_usage_refresh(tmp_path):
    result = _run(tmp_path, r"""
// The token warning threshold is 5 s away.
accountRows = [account({ expires_at: Math.floor(now / 1000) + 3600 + 5 })];
await mount();
let fired = 0;
const realBoundary = onAccountsTimeBoundary;
onAccountsTimeBoundary = (fade) => { fired++; return realBoundary(fade); };
window.jackedState._usageRefreshInProgress = true;
await advance(30000);
const during = fired;
window.jackedState._usageRefreshInProgress = false;
await refreshAndRender();              // the refresh end draws and sets the timer
await advance(10);
out({ during, writes, warning: html.includes('status-dot warning') });
""")
    assert result["during"] == 1
    assert result["writes"] == 1
    assert result["warning"] is True


def test_a_reset_that_passes_is_a_boundary_that_writes_out_the_marker(tmp_path):
    """The formatter only hides a marker after its reset (the compare cannot
    see that), so the reset time must be a boundary whose render writes the
    markup with no marker. This fails if the reset leaves the collector."""
    result = _run(tmp_path, r"""
accountRows = [account({ cached_5h_resets_at: iso(now + 90000) })];
await mount();
const markers = () => timeEls.filter((e) => e.dataset.fmt === 'elapsed');
const before = markers().length;
await advance(80000);
const early = writes;
await advance(20000);                  // the 5h reset passes
out({ before, early, writes, after: markers().length,
      hidden: markers().filter((e) => e.style.display === 'none').length });
""")
    assert result["before"] == 2
    assert result["early"] == 0
    assert result["writes"] == 1, "the reset is a time boundary that writes"
    assert result["after"] == 1, "the written markup has no 5h marker"
    assert result["hidden"] == 0
