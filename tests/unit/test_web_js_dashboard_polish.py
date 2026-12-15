"""Dashboard polish: alert stack, provider filter, accordions, Ctrl+K, overlay settings.

Node runs the real component sources against a minimal DOM stub; skipped when
node is not installed.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

COMPONENTS = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web" / "js" / "components"
ALERT_STACK_JS = COMPONENTS / "alert-stack.js"
POLISH_JS = COMPONENTS / "accounts-polish.js"
PALETTE_JS = COMPONENTS / "command-palette.js"
PAUSE_JS = COMPONENTS / "auto-swap-pause.js"
PROVIDER_JS = COMPONENTS.parent / "util" / "provider.js"
APPEARANCE_JS = COMPONENTS / "appearance-controls.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

_HARNESS = r"""
const fs = require('fs');
function makeEl(tag) {
    const el = {
        tagName: String(tag || '').toUpperCase(), children: [], attributes: {}, dataset: {},
        id: '', className: '', textContent: '', parentNode: null, _classes: new Set(), _l: {},
    };
    el.classList = {
        add: (...c) => c.forEach(x => el._classes.add(x)),
        remove: (...c) => c.forEach(x => el._classes.delete(x)),
        contains: (c) => el._classes.has(c),
        toggle: (c, f) => { const on = f === undefined ? !el._classes.has(c) : !!f; if (on) el._classes.add(c); else el._classes.delete(c); return on; },
    };
    el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
    el.getAttribute = (k) => (k in el.attributes ? el.attributes[k] : null);
    el.appendChild = (c) => { c.parentNode = el; el.children.push(c); return c; };
    el.insertBefore = (c, ref) => { c.parentNode = el; const i = el.children.indexOf(ref); el.children.splice(i < 0 ? el.children.length : i, 0, c); return c; };
    el.remove = () => { if (el.parentNode) { const i = el.parentNode.children.indexOf(el); if (i >= 0) el.parentNode.children.splice(i, 1); } el.parentNode = null; };
    el.addEventListener = (t, cb) => { (el._l[t] = el._l[t] || []).push(cb); };
    el.focus = () => { global.__focused = el; };
    el.querySelectorAll = () => [];
    return el;
}
function findById(root, id) {
    if (!root) return null;
    if (root.id === id) return root;
    for (const c of root.children || []) { const h = findById(c, id); if (h) return h; }
    return null;
}
const body = makeEl('body');
const docListeners = {};
global.document = {
    body, activeElement: null, createElement: makeEl,
    getElementById: (id) => findById(body, id),
    addEventListener: (t, cb, cap) => { (docListeners[t] = docListeners[t] || []).push(cb); },
};
global.navigator = { platform: 'Win32' };
const store = {};
global.localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
global.window = { jackedState: {}, open: (...a) => { global.__opened = a; } };
global.escapeHtml = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const toasts = [];
global.showToast = (m, t) => toasts.push({ m, t });
const calls = [];
global.api = {
    post: async (p) => { calls.push(['POST', p]); return {}; },
    put: async (p, b) => { calls.push(['PUT', p, b]); return {}; },
    get: async () => ({ pill_mode: 'worst', overlay_enabled: false, alerts_enabled: true }),
};
global.navigateTo = (r) => calls.push(['NAV', r]);
let rerenders = 0;
global.rerenderAccountsView = () => { rerenders++; };
const out = (o) => process.stdout.write('\n' + JSON.stringify(o) + '\n');
"""


def _run(tmp_path, sources, snippet):
    program = _HARNESS
    for src in sources:
        program += f"\neval(fs.readFileSync({json.dumps(str(src))}, 'utf8'));\n"
    program += snippet
    script = tmp_path / "polish.js"
    script.write_text(program, encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def test_alert_stack_mounts_into_column_and_strips_fixed_position(tmp_path):
    result = _run(tmp_path, [ALERT_STACK_JS], r"""
const fallback = makeEl('div');
fallback.classList.add('fixed', 'top-16', 'bg-amber-900/95');
mountTopAlertBanner(fallback);
const toBody = fallback.parentNode === body && fallback.classList.contains('fixed');
const stack = makeEl('div'); stack.id = 'alert-banner-stack'; body.appendChild(stack);
const banner = makeEl('div');
banner.classList.add('fixed', 'top-4', 'left-1/2', '-translate-x-1/2', 'z-50', 'max-w-lg', 'bg-teal-900/95');
mountTopAlertBanner(banner);
out({ toBody, inStack: banner.parentNode === stack,
      classes: Array.from(banner._classes) });
""")
    assert result["toBody"] is True
    assert result["inStack"] is True
    assert not {"fixed", "top-4", "max-w-lg"} & set(result["classes"])
    assert "bg-teal-900/95" in result["classes"] and "pointer-events-auto" in result["classes"]


def test_provider_filter_chips_and_filtering(tmp_path):
    result = _run(tmp_path, [POLISH_JS], r"""
const accts = [
    { id: 1, provider: 'claude' }, { id: 2, provider: 'codex' }, { id: 3, provider: 'codex' },
];
const single = renderProviderFilterBar([{ id: 1, provider: 'claude' }]);
const bar = renderProviderFilterBar(accts);
window.jackedState.providerFilter = 'codex';
const codexOnly = filterAccountsByProvider(accts).map(a => a.id);
window.jackedState.providerFilter = 'grok';
const healed = filterAccountsByProvider(accts).map(a => a.id);
const healedFilter = window.jackedState.providerFilter;
const chip = { getAttribute: () => 'claude' };
docListeners.click[0]({ target: { closest: () => chip } });
const afterClick = window.jackedState.providerFilter;
const details = { open: true, getAttribute: (k) => (k === 'data-accordion' ? 'swap-history' : null) };
docListeners.toggle[0]({ target: details });
const evidence = makeEl('details');
evidence.classList.add('session-evidence-details');
evidence.setAttribute('data-session-id', 'abc123');
evidence.open = true;
docListeners.toggle[0]({ target: evidence });
const sessionOpen = sessionEvidenceOpenAttr('abc123');
evidence.open = false;
docListeners.toggle[0]({ target: evidence });
out({ single, bar, codexOnly, healed, healedFilter, afterClick, rerenders,
      stored: localStorage.getItem('jacked_accordion_swap_history'),
      openAttr: accordionOpenAttr('swap-history'), closedAttr: accordionOpenAttr('decision-log'),
      sessionOpen, sessionClosed: sessionEvidenceOpenAttr('abc123'), otherSession: sessionEvidenceOpenAttr('zzz') });
""")
    assert result["single"] == ""
    assert 'data-provider-filter="all"' in result["bar"] and 'aria-pressed="true"' in result["bar"]
    assert ">Codex<" in result["bar"] and ">2</span>" in result["bar"]
    assert result["codexOnly"] == [2, 3]
    assert result["healed"] == [1, 2, 3] and result["healedFilter"] == "all"
    assert result["afterClick"] == "claude" and result["rerenders"] == 1
    assert result["stored"] == "1"
    assert result["openAttr"] == " open" and result["closedAttr"] == ""
    # An open session evidence toggle survives the card rebuild of a refresh.
    assert result["sessionOpen"] == " open"
    assert result["sessionClosed"] == "" and result["otherSession"] == ""


def test_priority_move_under_a_filter_skips_hidden_accounts(tmp_path):
    """With Claude shown, moving card 4 up must trade places with card 2 (the
    next SHOWN card), not with the hidden Codex account 3 between them."""
    result = _run(tmp_path, [POLISH_JS], r"""
const accts = [
    { id: 1, provider: 'claude', priority: 0 }, { id: 2, provider: 'claude', priority: 1 },
    { id: 3, provider: 'codex', priority: 2 }, { id: 4, provider: 'claude', priority: 3 },
    { id: 5, provider: 'claude', priority: 4, is_deleted: true },
];
const unfiltered = priorityOrderAfterMove(accts, 4, -1);
window.jackedState.providerFilter = 'claude';
out({ unfiltered, filtered: priorityOrderAfterMove(accts, 4, -1),
      top: priorityOrderAfterMove(accts, 1, -1), bottom: priorityOrderAfterMove(accts, 4, 1) });
""")
    assert result["unfiltered"] == [1, 2, 4, 3]
    assert result["filtered"] == [1, 4, 3, 2]
    assert result["top"] is None and result["bottom"] is None


def test_command_palette_commands_filtering_and_safe_labels(tmp_path):
    result = _run(tmp_path, [PROVIDER_JS, PALETTE_JS], r"""
(async () => {
const switched = [];
global.activateAccountFromDashboard = (id, email) => switched.push([id, email]);
window.jackedState.accounts = [
    { id: 4, email: 'a@x.com', display_name: '<img src=x>', provider: 'codex', is_active: true },
    { id: 5, email: 'gone@x.com', is_active: false },
    { id: 6, email: 'current@x.com', is_active: 1 },
    { id: 7, email: 'off@x.com', is_active: 0 },
];
window.jackedState.activeCredentialAccountId = 6;
window.jackedState.swapSettings = { auto_swap_enabled: true };
const labels = buildPaletteCommands().map(c => c.label);
const filtered = filterPaletteCommands(buildPaletteCommands(), 'pause auto').map(c => c.label);
docListeners.keydown[0]({ ctrlKey: true, key: 'k', preventDefault() {} });
const overlay = document.getElementById('command-palette');
const dialog = overlay.children[0];
const list = dialog.children[1];
const rowTexts = list.children.map(r => r.children.map(c => c.textContent).join('|'));
const useIdx = rowTexts.findIndex(t => t.startsWith('Use <img src=x>'));
runPaletteCommand(useIdx);
const closed = !document.getElementById('command-palette');
window.jackedState.credentialActivationAllowed = false;
const lockedLabels = buildPaletteCommands().map(c => c.label);
const pause = filterPaletteCommands(buildPaletteCommands(), 'pause')[0];
await pause.run();
out({ labels, filtered, dialogRole: dialog.attributes.role, useIdx, useRow: rowTexts[useIdx], closed, switched, lockedLabels, calls, toasts });
})();
""")
    assert "Go to Accounts" in result["labels"] and "Use <img src=x>" in result["labels"]
    # The palette offers Use for exactly the cards that show Use Account:
    # enabled (is_active may be 0/1) and not the account Claude Code uses now.
    assert not any(x in label for label in result["labels"] for x in ("gone@x.com", "current@x.com", "off@x.com"))
    assert result["filtered"] == ["Pause auto-swap for 30 minutes"]
    assert result["dialogRole"] == "dialog"
    assert result["useIdx"] >= 0 and result["closed"] is True
    assert result["useRow"] == "Use <img src=x>|Codex"  # the provider name from util/provider.js
    assert result["switched"] == [["4", "a@x.com"]]
    assert not any(label.startswith("Use ") for label in result["lockedLabels"])
    assert ["POST", "/api/settings/swap-pause?minutes=30"] in result["calls"]
    assert all("\u2014" not in label for label in result["labels"])


def test_palette_offers_only_the_pause_command_that_does_something(tmp_path):
    """It offered Pause and Resume whatever the state, and its pause skipped the
    bookkeeping the Auto-swap panel does, so the dashboard then called the
    user's own pause "(manual switch)"."""
    result = _run(tmp_path, [PROVIDER_JS, PAUSE_JS, PALETTE_JS], r"""
(async () => {
const recorded = [];
recordSwapPause = (until) => recorded.push(until);  // the Auto-swap panel is not loaded here
const pauseLabels = () => buildPaletteCommands().map(c => c.label).filter(l => /auto-swap/i.test(l));
// Off, with the 15-minute hold a manual switch sets: no pause (the server's rule).
window.jackedState.swapSettings = { auto_swap_enabled: false, auto_swap_paused_until: '2099-01-01T00:00:00Z' };
const off = pauseLabels();
window.jackedState.swapSettings = { auto_swap_enabled: true };
const on = pauseLabels();
api.post = async (p) => { calls.push(['POST', p]); return { paused_until: '2099-01-01T00:00:00Z' }; };
await filterPaletteCommands(buildPaletteCommands(), 'pause')[0].run();
window.jackedState.swapSettings = { auto_swap_enabled: true, auto_swap_paused_until: '2099-01-01T00:00:00Z' };
const paused = pauseLabels();
await filterPaletteCommands(buildPaletteCommands(), 'resume')[0].run();
out({ off, on, paused, recorded, calls });
})();
""")
    assert result["off"] == []
    assert result["on"] == ["Pause auto-swap for 30 minutes"]
    assert result["paused"] == ["Resume auto-swap"]
    assert result["recorded"] == ["2099-01-01T00:00:00Z", None]
    assert result["calls"] == [["POST", "/api/settings/swap-pause?minutes=30"], ["POST", "/api/settings/swap-resume"]]


def test_palette_keys_work_from_any_row_and_hover_needs_a_real_move(tmp_path):
    """Keys were bound to the input only, Tab walked out of an aria-modal
    dialog, and mouseenter (which fires when the list is drawn under a still
    pointer) moved the selection, so Enter ran the row under the mouse."""
    result = _run(tmp_path, [PROVIDER_JS, PALETTE_JS], r"""
window.jackedState.swapSettings = {};
openCommandPalette();
const dialog = document.getElementById('command-palette').children[0];
const [input, list] = dialog.children;
const key = (k) => { let stopped = false; dialog._l.keydown[0]({ key: k, preventDefault() { stopped = true; } }); return stopped; };
key('ArrowDown');
const afterArrow = list.children.map(r => r.attributes['aria-selected']).indexOf('true');
global.__focused = null;
const tabKept = key('Tab') && global.__focused === input;
const rowTab = list.children[0].tabIndex;
const hoverEvents = Object.keys(list.children[3]._l);
list.children[3]._l.mousemove[0]();
const afterMove = list.children.map(r => r.attributes['aria-selected']).indexOf('true');
key('Escape');
global.Swal = { isVisible: () => true };
openCommandPalette();
out({ afterArrow, tabKept, rowTab, hoverEvents, afterMove, underSwal: !!document.getElementById('command-palette') });
""")
    assert result["afterArrow"] == 1
    assert result["tabKept"] is True and result["rowTab"] == -1
    assert "mouseenter" not in result["hoverEvents"] and result["afterMove"] == 3
    assert result["underSwal"] is False


def test_command_palette_has_no_open_animation():
    source = PALETTE_JS.read_text(encoding="utf-8")
    for token in ("animate-", "transition-all", "duration-", "@keyframes"):
        assert token not in source


def test_appearance_overlay_state_and_saves(tmp_path):
    result = _run(tmp_path, [APPEARANCE_JS], r"""
const state = _overlayStateFromSummary({ pill_mode: 'icon', overlay_enabled: false, alerts_enabled: true });
const fallback = _overlayStateFromSummary({ pill_mode: 'bogus' });
const html = _overlaySectionHtml(state);
(async () => {
    await _saveOverlaySetting('menubar_pill_mode', 'worst');
    await _saveOverlaySetting('desktop_overlay_enabled', true);
    out({ state, fallback, html, calls });
})();
""")
    assert result["state"] == {
        "menubar_pill_mode": "icon", "desktop_overlay_enabled": False, "desktop_alerts_enabled": True,
    }
    assert result["fallback"]["menubar_pill_mode"] == "active"
    assert 'data-pill-mode="icon" aria-pressed="true"' in result["html"]
    assert 'data-setting="desktop_overlay_enabled" aria-label="Floating Mini-HUD"' in result["html"]
    assert ["PUT", "/api/settings/menubar_pill_mode", {"value": "worst"}] in result["calls"]
    assert ["PUT", "/api/settings/desktop_overlay_enabled", {"value": True}] in result["calls"]
    assert "\u2014" not in result["html"]
