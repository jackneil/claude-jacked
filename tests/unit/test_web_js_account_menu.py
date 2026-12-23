"""Account-card kebab (three-dot) overflow menu.

The rare actions (copy launch command, rename, re-auth, enable/disable,
delete) and the occasionally-useful metadata (account id, organization) moved
off the card face into an overflow menu. These properties matter and are
pinned here:

* every menu row keeps the LEGACY button class and data-* attributes, so the
  handlers already bound in account-actions.js keep working untouched;
* the menu cannot get stuck open — a re-render drops the open reference, and
  the close listener runs in the CAPTURE phase so an item handler that calls
  stopPropagation() (.btn-edit-label does) cannot strand it;
* it opens up when it does not fit below its button in the window.

The web UI is plain browser JS with no bundler or JS test harness, so these
tests drive ``node`` from pytest: each case evals the component source inside a
minimal DOM stub and asserts on rendered output and handler behavior. Skipped
when node is not on PATH.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web"
ACCOUNTS_JS = WEB / "js" / "components" / "accounts.js"
ACCOUNT_ACTIONS_JS = WEB / "js" / "components" / "account-actions.js"
ACCOUNT_MENU_JS = WEB / "js" / "components" / "account-menu.js"
APP_JS = WEB / "js" / "app.js"
STYLE_CSS = WEB / "css" / "style.css"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


# ---------------------------------------------------------------------------
# Render harness (accounts.js)
# ---------------------------------------------------------------------------

# Sloppy-mode eval of the component source so its function declarations leak
# into module scope where the appended snippet can call them. eval is safe
# here: it only executes first-party component source checked into this repo,
# never external or user-supplied input, and it is the only way to load
# non-module browser scripts for unit testing.
_RENDER_HARNESS = r"""
global.escapeHtml = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
global.TOKEN_EXPIRY_WARN_SECS = 3600;
global.window = { jackedState: { activeCredentialAccountId: null, swapSettings: {}, accounts: [] } };
// Sibling components the card calls into — not under test here.
global.renderTokenPills = () => '<span data-stub="pills"></span>';
global.providerBadge = (p) => '<span data-stub="badge">' + p + '</span>';
global.renderUsageBar = () => '<div data-stub="bar"></div>';
global.renderActiveSessions = () => '<div data-stub="sessions"></div>';
global.windowElapsed = () => 0;
global.renderModelBar = () => '<div data-stub="model-bar"></div>';
global.usageBarOpts = () => undefined;
global.renderUsageBlockBadge = () => '';
global.usageTextClass = () => 'text-green-400';
const out = (o) => process.stdout.write('\n' + JSON.stringify(o) + '\n');
eval(__TARGET__.map((f) => require('fs').readFileSync(f, 'utf8')).join('\n;\n'));
escapeHtml = global.escapeHtml;
providerBadge = global.providerBadge;
"""


def _run_render(tmp_path, snippet):
    # utils.js, accounts.js and the scripts split from it, in page order, in one scope.
    files = [
        WEB / "js" / "utils.js", WEB / "js" / "util" / "provider.js", ACCOUNTS_JS,
        ACCOUNTS_JS.with_name("account-identity.js"), ACCOUNT_MENU_JS,
        ACCOUNTS_JS.with_name("account-status.js"), ACCOUNTS_JS.with_name("account-switch-hint.js"),
    ]
    program = _RENDER_HARNESS.replace("__TARGET__", json.dumps([str(f) for f in files])) + snippet
    script = tmp_path / "render.js"
    script.write_text(program, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(script)], capture_output=True, text=True,
        encoding="utf-8", timeout=30,
    )
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def _actions(tmp_path, **acct):
    base = {"id": 1, "email": "a@x.com", "provider": "claude", "is_active": True,
            "validation_status": "valid"}
    base.update(acct)
    return _run_render(tmp_path, f"out({{ html: renderActionButtons({json.dumps(base)}) }});")["html"]


def _card(tmp_path, **acct):
    base = {"id": 1, "email": "a@x.com", "provider": "claude", "is_active": True,
            "validation_status": "valid", "priority": 0}
    base.update(acct)
    return _run_render(tmp_path, f"out({{ html: renderAccountCard({json.dumps(base)}, 0, 1) }});")["html"]


def test_account_actions_mark_each_live_login_separately(tmp_path):
    html = _run_render(tmp_path, """
window.jackedState.activeCredentialAccountId = 1;
out(['claude', 'codex', 'grok', 'antigravity', 'codex'].map((provider, i) =>
    renderActionButtons({id: i + 1, provider, is_active: true, is_active_account: i > 0 && i < 4})));
""")
    for card, label in zip(html, ["Claude Code", "new Codex sessions", "Grok", "Antigravity"]):
        assert "Active" in card and label in card
        assert "btn-use-account" not in card
    assert "btn-use-account" in html[4]


def _item(html, cls):
    """Extract the <button> carrying `cls`, or None."""
    if cls not in html:
        return None
    start = html.rindex("<button", 0, html.index(cls))
    return html[start:html.index("</button>", start)]


def _menu_panel(html):
    marker = '<div class="account-menu '
    assert marker in html, "every card renders an overflow menu panel"
    return html[html.index(marker):]


# ---------------------------------------------------------------------------
# Syntax
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("js_file", [ACCOUNTS_JS, ACCOUNT_ACTIONS_JS, ACCOUNT_MENU_JS], ids=lambda p: p.name)
def test_node_syntax_check(js_file):
    proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

class TestKebabButton:
    def test_renders_on_every_card_state(self, tmp_path):
        states = [
            {"id": 1, "provider": "claude", "is_active": True, "validation_status": "valid"},
            {"id": 2, "provider": "claude", "is_active": False, "validation_status": "invalid"},
            {"id": 3, "provider": "codex", "is_active": True, "validation_status": "valid"},
        ]
        for acct in states:
            html = _actions(tmp_path, **acct)
            btn = _item(html, "btn-account-menu")
            assert btn is not None, f"no kebab for {acct}"
            assert f'data-id="{acct["id"]}"' in btn
            assert 'aria-haspopup="menu"' in btn
            assert 'aria-expanded="false"' in btn
            assert 'aria-label="Account actions"' in btn
            assert 'title="More actions"' in btn
            # Stroke-based inline SVG in the existing card idiom, no emoji
            assert 'class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"' in btn

    def test_wrapper_is_positioned_and_panel_clears_sibling_cards(self, tmp_path):
        html = _actions(tmp_path)
        assert '<div class="account-menu-wrap relative">' in html
        panel = _menu_panel(html)
        assert 'role="menu"' in panel
        assert "hidden" in panel.split(">")[0], "panel starts hidden"
        assert "z-30" in panel.split(">")[0], "panel must clear sibling grid cards"
        assert "min-w-[13rem]" in panel

    def test_attention_dot_only_for_invalid_or_expired(self, tmp_path):
        dot = '<span class="account-menu-dot"'
        # Healthy / checking / disabled-but-valid: no dot
        assert dot not in _actions(tmp_path, validation_status="valid")
        assert dot not in _actions(tmp_path, validation_status="checking")
        assert dot not in _actions(tmp_path, is_active=False, validation_status="valid")
        # invalid
        assert dot in _actions(tmp_path, validation_status="invalid")
        # expired, non-refreshable token
        assert dot in _actions(
            tmp_path, validation_status="valid", is_expired=True, has_refresh_token=False,
        )

    def test_attention_dot_for_keeper_needs_reauth(self, tmp_path):
        """The keeper saw every token rejected: the dot points at Re-auth,
        which stays in the menu and enabled."""
        dot = '<span class="account-menu-dot"'
        html = _actions(
            tmp_path, validation_status="valid",
            keeper_state={"last_status": "needs_reauth"},
        )
        assert dot in html
        assert "btn-reauth" in _menu_panel(html)
        assert dot not in _actions(
            tmp_path, validation_status="valid", keeper_state={"last_status": "ok"},
        )

    def test_use_account_stays_on_the_card_face(self, tmp_path):
        html = _actions(tmp_path)
        before_menu = html[:html.index('<div class="account-menu-wrap')]
        assert "btn-use-account" in before_menu
        # Everything rare moved into the menu
        for cls in ("btn-toggle", "btn-delete", "btn-reauth", "btn-copy-cmd", "btn-edit-label"):
            assert cls not in before_menu, f"{cls} must not sit on the card face"


class TestMetadataHeader:
    def test_shows_account_id_and_org_name(self, tmp_path):
        html = _actions(tmp_path, id=7, organization_name="Acme Inc")
        panel = _menu_panel(html)
        assert 'role="presentation"' in panel
        assert "Account #7" in panel
        assert "Acme Inc" in panel
        # Header sits above the items, separated by a border
        assert panel.index("Account #7") < panel.index("btn-copy-cmd")
        assert "border-b border-slate-700" in panel

    def test_falls_back_to_truncated_org_uuid(self, tmp_path):
        html = _actions(tmp_path, organization_uuid="abcdef1234567890")
        panel = _menu_panel(html)
        assert "abcdef12…" in panel
        assert "abcdef1234567890" not in panel

    def test_org_line_omitted_when_unknown(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path, id=4))
        assert "Account #4" in panel
        assert "text-[11px] text-slate-500" not in panel

    def test_org_name_is_escaped(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path, organization_name='<img src=x>"'))
        assert "<img src=x>" not in panel
        assert "&lt;img src=x&gt;" in panel


class TestMenuItems:
    def test_claude_enabled_labeled_account(self, tmp_path):
        html = _actions(tmp_path, id=9, email="a@x.com", display_name="Work Max")
        panel = _menu_panel(html)
        order = [panel.index(c) for c in
                 ("btn-copy-cmd", "btn-edit-label", "btn-reauth", "btn-toggle", "btn-delete")]
        assert order == sorted(order), "menu order: copy, rename, re-auth, toggle, delete"
        assert "Copy launch command" in panel
        assert "Rename" in panel and "Add label" not in panel
        assert "Re-auth" in panel
        assert "Disable" in panel and ">Enable<" not in panel
        assert "Delete account" in panel

    def test_unlabeled_account_says_add_label(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path, email="a@x.com", display_name="a@x.com"))
        assert "Add label" in panel
        assert ">Rename<" not in panel

    def test_disabled_account_offers_enable(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path, is_active=False))
        assert "Enable" in panel and "Disable" not in panel
        toggle = _item(panel, "btn-toggle")
        assert 'data-active="false"' in toggle

    def test_codex_account_has_no_claude_reauth_row(self, tmp_path):
        """Codex re-auth is its own row (test_web_js_accounts_reauth.py); the
        Claude row, which runs Claude OAuth, never lands on a Codex card."""
        panel = _menu_panel(_actions(tmp_path, provider="codex"))
        assert 'class="btn-reauth ' not in panel
        # everything else is still there
        for cls in ("btn-copy-cmd", "btn-edit-label", "btn-toggle", "btn-delete"):
            assert cls in panel

    def test_codex_copies_the_codex_launch_command(self, tmp_path):
        """`jacked claude <id>` refuses a Codex account. Copy the command that works."""
        panel = _menu_panel(_actions(tmp_path, provider="codex", id=4))
        assert 'data-cmd="jacked codex launch 4"' in panel
        assert "jacked claude" not in panel

    def test_grok_menu_has_its_own_reauth_and_no_claude_rows(self, tmp_path):
        """Grok has no launch command and no Claude Code token. Its re-auth opens
        the Grok sign-in, so it is a different control from the Claude re-auth."""
        panel = _menu_panel(_actions(tmp_path, provider="grok", id=6, email="g@x.com"))
        assert "btn-copy-cmd" not in panel
        assert "btn-authorize-cc" not in panel
        assert "Claude Code" not in panel
        assert "btn-reauth " not in panel and 'btn-reauth"' not in panel
        row = _item(panel, "btn-reauth-grok")
        assert row is not None
        assert 'data-id="6"' in row and ">Re-auth<" in row
        for cls in ("btn-edit-label", "btn-toggle", "btn-delete"):
            assert cls in panel

    def test_antigravity_menu_has_its_own_reauth_and_no_claude_rows(self, tmp_path):
        """Antigravity has no launch command and no Claude Code token."""
        panel = _menu_panel(_actions(tmp_path, provider="antigravity", id=8, email="agy@gmail.com"))
        assert "btn-copy-cmd" not in panel
        assert "btn-authorize-cc" not in panel
        assert "Claude Code" not in panel
        row = _item(panel, "btn-reauth-antigravity")
        assert row is not None
        assert 'data-id="8"' in row and ">Re-auth<" in row
        for cls in ("btn-edit-label", "btn-toggle", "btn-delete"):
            assert cls in panel

    def test_items_carry_legacy_handler_classes_and_data(self, tmp_path):
        html = _actions(tmp_path, id=12, email="z@x.com", display_name="Personal")
        copy_item = _item(html, "btn-copy-cmd")
        assert 'data-cmd="jacked claude 12"' in copy_item
        rename = _item(html, "btn-edit-label")
        assert 'data-id="12"' in rename and 'data-label="Personal"' in rename
        reauth = _item(html, "btn-reauth")
        assert 'data-id="12"' in reauth and 'data-email="z@x.com"' in reauth
        toggle = _item(html, "btn-toggle")
        assert 'data-id="12"' in toggle and 'data-active="true"' in toggle
        delete = _item(html, "btn-delete")
        assert 'data-id="12"' in delete
        for item in (copy_item, rename, reauth, toggle, delete):
            assert 'role="menuitem"' in item
            assert "px-3 py-2 text-xs" in item
            assert 'stroke="currentColor" viewBox="0 0 24 24"' in item, "stroke icon, no emoji"

    def test_delete_row_is_red_and_last(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path))
        delete = _item(panel, "btn-delete")
        assert "text-red-400 hover:text-red-300 hover:bg-red-900/30" in delete
        assert 'role="separator"' in panel
        assert panel.index('role="separator"') < panel.index("btn-delete")

    def test_no_ai_slop_tells(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path, validation_status="invalid"))
        for banned in ("backdrop-blur", "border-l-4", "border-l-2", "gradient",
                       "purple", "violet", "shadow-purple", "uppercase"):
            assert banned not in panel, f"banned design tell in menu: {banned}"


class TestCardHeader:
    def test_same_email_workspaces_keep_stable_numbers_after_reordering(self, tmp_path):
        headings = _run_render(tmp_path, r"""
global.localStorage = { getItem: () => 'dismissed' };
const rows = [21, 47].map(id => ({ id, provider: 'codex', email: 'shared@example.org',
    is_active: true, validation_status: 'valid', organization_uuid: 'workspace-' + id }));
function numbers() {
    return Array.from(renderAccounts(rows).matchAll(/class="account-secondary [^>]+>Account #(\d+)</g), m => m[1]);
}
const before = numbers();
rows[0].priority = 1;
out([before, numbers()]);
""")
        assert headings == [["21", "47"], ["47", "21"]]

    def test_personal_org_identifiers_stay_in_the_menu(self, tmp_path):
        for org, detail in [("a@x.com's Organization", "a@x.com's Organization"), (None, "abcdef12")]:
            html = _card(tmp_path, organization_name=org, organization_uuid="abcdef1234567890")
            heading, menu = html.split('<div class="account-menu-wrap', 1)
            assert detail in menu and detail not in heading
            assert ">a@x.com</span>" in heading

    def test_pencil_removed_from_header_but_card_keeps_the_rest(self, tmp_path):
        html = _card(tmp_path, display_name="Work Max", organization_name="Acme")
        header = html[:html.index('<div class="account-menu-wrap')]
        assert "btn-edit-label" not in header, "Rename lives in the menu now"
        # Everything else in the header survives untouched
        assert "btn-refresh-single" in html, "the refresh button is in row 2, after the menu"
        assert 'data-stub="pills"' in header, "token pills"
        assert 'data-stub="badge">claude' in header, "provider badge"
        assert '<span class="status-dot' in header
        assert ">a@x.com</span>" in header, "the email is the title"
        assert ">Work Max</span>" in header, "the label sits next to it"
        assert ">Acme</span>" in header, "and so does the organization"

    def test_card_renders_exactly_one_menu(self, tmp_path):
        html = _card(tmp_path)
        assert html.count("btn-account-menu") == 1
        assert html.count('class="account-menu ') == 1
        assert "delete-confirm-container" in html, "inline delete confirm target survives"


# ---------------------------------------------------------------------------
# Behavior harness (account-actions.js)
# ---------------------------------------------------------------------------

# A DOM stub with just enough of the real API for the menu code: class lists,
# closest()/querySelector(All) with tag/class/attribute selectors, focus
# tracking, and recorded listeners so the test can dispatch synthetic events
# through capture -> target -> bubble -> document, exactly as a browser would.
_BEHAVIOR_HARNESS = r"""
const fs = require('fs');
const TARGET = __TARGET__;

function makeEl(tag) {
    const el = {
        tagName: (tag || '').toUpperCase(),
        children: [],
        dataset: {},
        attributes: {},
        id: '',
        className: '',
        textContent: '',
        innerHTML: '',
        parentNode: null,
        style: {},
        disabled: false,
        _classes: new Set(),
        _listeners: {},
    };
    el.classList = {
        add: (...cs) => cs.forEach(c => el._classes.add(c)),
        remove: (...cs) => cs.forEach(c => el._classes.delete(c)),
        contains: (c) => el._classes.has(c),
        toggle: (c, on) => (on === undefined ? !el._classes.has(c) : on) ? el._classes.add(c) : el._classes.delete(c),
    };
    el.setAttribute = (k, v) => {
        el.attributes[k] = String(v);
        if (k === 'class') String(v).split(/\s+/).filter(Boolean).forEach(c => el._classes.add(c));
        if (k.indexOf('data-') === 0) {
            const key = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
            el.dataset[key] = String(v);
        }
    };
    el.getAttribute = (k) => (k in el.attributes ? el.attributes[k] : null);
    el.appendChild = (c) => { c.parentNode = el; el.children.push(c); return c; };
    el.prepend = (c) => { c.parentNode = el; el.children.unshift(c); return c; };
    el.remove = () => {
        if (el.parentNode) {
            const i = el.parentNode.children.indexOf(el);
            if (i >= 0) el.parentNode.children.splice(i, 1);
        }
        el.parentNode = null;
    };
    el.addEventListener = (type, cb, capture) => {
        const key = type + (capture ? ':capture' : ':bubble');
        (el._listeners[key] = el._listeners[key] || []).push(cb);
    };
    el.insertAdjacentHTML = () => {};
    el.focus = () => { global.document.activeElement = el; };
    el.matches = (sel) => matchesSelector(el, sel);
    el.closest = (sel) => {
        let node = el;
        while (node) {
            if (node.matches && node.matches(sel)) return node;
            node = node.parentNode;
        }
        return null;
    };
    el.contains = (other) => {
        let node = other;
        while (node) { if (node === el) return true; node = node.parentNode; }
        return false;
    };
    el.querySelectorAll = (sel) => collect(el, sel);
    el.querySelector = (sel) => collect(el, sel)[0] || null;
    return el;
}

// Supports "tag", ".cls", "tag.a.b", "[attr]", "[attr=\"val\"]" and comma lists.
function matchesSelector(el, sel) {
    return String(sel).split(',').some(raw => {
        const part = raw.trim();
        if (!part) return false;
        const tagMatch = part.match(/^[a-zA-Z][\w-]*/);
        const tag = tagMatch ? tagMatch[0] : null;
        if (tag && el.tagName !== tag.toUpperCase()) return false;
        const rest = tag ? part.slice(tag.length) : part;
        const tokens = rest.match(/\.[-\w]+|\[[^\]]+\]|#[-\w]+/g) || [];
        if (!tag && tokens.length === 0) return false;
        return tokens.every(tok => {
            if (tok[0] === '.') return el._classes.has(tok.slice(1));
            if (tok[0] === '#') return el.id === tok.slice(1);
            const m = tok.slice(1, -1).match(/^([-\w]+)(?:=["']?([^"'\]]*)["']?)?$/);
            if (!m) return false;
            const val = el.attributes[m[1]];
            if (val === undefined) return false;
            return m[2] === undefined || val === m[2];
        });
    });
}

function collect(root, sel) {
    const acc = [];
    (function walk(node) {
        for (const child of node.children || []) {
            if (child.matches && child.matches(sel)) acc.push(child);
            walk(child);
        }
    })(root);
    return acc;
}

function findById(root, id) {
    if (!root) return null;
    if (root.id === id) return root;
    for (const c of root.children || []) {
        const hit = findById(c, id);
        if (hit) return hit;
    }
    return null;
}

const body = makeEl('body');
const _toasts = [];
const _docListeners = {};
const _localStore = {};

const _winListeners = {};
global.window = { jackedState: {}, innerHeight: 900,
    addEventListener: (type, cb) => { (_winListeners[type] = _winListeners[type] || []).push(cb); } };
global.localStorage = {
    getItem: (k) => Object.prototype.hasOwnProperty.call(_localStore, k) ? _localStore[k] : null,
    setItem: (k, v) => { _localStore[k] = String(v); },
    removeItem: (k) => { delete _localStore[k]; },
};
global.setInterval = () => 1;
global.clearInterval = () => {};
global.document = {
    body,
    activeElement: null,
    createElement: makeEl,
    createTextNode: (t) => ({ nodeType: 3, textContent: String(t), parentNode: null }),
    getElementById: (id) => findById(body, id),
    querySelector: (sel) => collect(body, sel)[0] || null,
    querySelectorAll: (sel) => collect(body, sel),
    // The capture flag is recorded, not ignored: __click below dispatches
    // capture-phase document listeners BEFORE the target's own handlers, which
    // is the whole point of the outside-click fix.
    addEventListener: (type, cb, capture) => {
        (_docListeners[type] = _docListeners[type] || []).push({ cb, capture: !!capture });
    },
};
global.api = { get: async () => ({}), post: async () => ({}), patch: async () => ({}),
               delete: async () => ({}) };
global.escapeHtml = (s) => String(s == null ? '' : s);
global.showToast = (message, type) => _toasts.push({ message, type });
global.refreshAndRender = async () => {};
global.Swal = { fire: async () => ({ isConfirmed: false }) };
global.__toasts = _toasts;
global.__docListeners = _docListeners;
global.__winListeners = _winListeners;
global.__makeEl = makeEl;
global.__body = body;

// Build a card: #accounts-list > card > [refresh-single, menu-wrap > kebab + menu]
global.__buildCard = function(id) {
    const card = makeEl('div');
    card.setAttribute('class', 'provider-card provider-claude card-hover');
    card.setAttribute('data-account-id', String(id));
    // The per-card refresh-usage icon sits on the card FACE, outside the menu,
    // and its handler calls e.stopPropagation(). It is the real-world outside
    // click that a bubble-phase close listener would never see.
    const refresh = makeEl('button');
    refresh.setAttribute('class', 'btn-refresh-single');
    refresh.setAttribute('data-id', String(id));
    card.appendChild(refresh);
    const wrap = makeEl('div');
    wrap.setAttribute('class', 'account-menu-wrap relative');
    const kebab = makeEl('button');
    kebab.setAttribute('class', 'btn-account-menu');
    kebab.setAttribute('data-id', String(id));
    kebab.setAttribute('aria-expanded', 'false');
    const menu = makeEl('div');
    menu.setAttribute('class', 'account-menu hidden');
    menu.setAttribute('role', 'menu');
    menu._classes.add('hidden');
    const header = makeEl('div');
    header.setAttribute('class', 'menu-header');
    header.setAttribute('role', 'presentation');
    menu.appendChild(header);
    const items = {};
    for (const cls of ['btn-copy-cmd', 'btn-edit-label', 'btn-reauth', 'btn-toggle', 'btn-delete']) {
        const item = makeEl('button');
        item.setAttribute('class', cls + ' account-menu-item');
        item.setAttribute('role', 'menuitem');
        item.setAttribute('data-id', String(id));
        item.setAttribute('data-active', 'true');
        item.setAttribute('data-cmd', 'jacked claude ' + id);
        menu.appendChild(item);
        items[cls] = item;
    }
    wrap.appendChild(kebab);
    wrap.appendChild(menu);
    card.appendChild(wrap);
    return { card, wrap, kebab, menu, header, items, refresh };
};

// Full browser order: capture walks DOWN from document to the list, the target's
// own listeners run, and only then does the event bubble back up. stopPropagation()
// in a target handler kills the bubble half — capture listeners have already run,
// which is exactly why the outside-click close is bound with capture=true.
global.__click = function(list, target) {
    const ev = { type: 'click', target, _stopped: false,
                 preventDefault() {}, stopPropagation() { ev._stopped = true; } };
    const docs = _docListeners['click'] || [];
    docs.filter(l => l.capture).forEach(l => l.cb(ev));
    (list._listeners['click:capture'] || []).forEach(cb => cb(ev));
    (target._listeners['click:bubble'] || []).forEach(cb => cb(ev));
    if (ev._stopped) return ev;
    (list._listeners['click:bubble'] || []).forEach(cb => cb(ev));
    docs.filter(l => !l.capture).forEach(l => l.cb(ev));
    return ev;
};

global.__keydown = function(list, target, key) {
    const ev = { type: 'keydown', key, target, defaultPrevented: false,
                 preventDefault() { ev.defaultPrevented = true; }, stopPropagation() {} };
    const docs = _docListeners['keydown'] || [];
    docs.filter(l => l.capture).forEach(l => l.cb(ev));
    (list._listeners['keydown:bubble'] || []).forEach(cb => cb(ev));
    docs.filter(l => !l.capture).forEach(l => l.cb(ev));
    return ev;
};

const out = (o) => process.stdout.write('\n' + JSON.stringify(o) + '\n');
eval(fs.readFileSync(TARGET, 'utf8'));
"""


def _run_behavior(tmp_path, snippet):
    # account-menu.js then account-actions.js, in one scope as on the page.
    combined = tmp_path / "menu-and-actions.js"
    combined.write_text("\n;\n".join(
        p.read_text(encoding="utf-8") for p in (ACCOUNT_MENU_JS, ACCOUNT_ACTIONS_JS)), encoding="utf-8")
    program = (
        _BEHAVIOR_HARNESS.replace("__TARGET__", json.dumps(str(combined)))
        + "\n" + snippet
    )
    script = tmp_path / "behavior.js"
    script.write_text(program, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(script)], capture_output=True, text=True,
        encoding="utf-8", timeout=30,
    )
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


_TWO_CARDS = r"""
const list = __makeEl('div');
list.id = 'accounts-list';
__body.appendChild(list);
const a = __buildCard(1);
const b = __buildCard(2);
list.appendChild(a.card);
list.appendChild(b.card);
bindAccountEvents();
const isOpen = (c) => !c.menu.classList.contains('hidden');
"""


class TestMenuBehavior:
    def test_toggle_open_and_close(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
__click(list, a.kebab);
const afterOpen = { open: isOpen(a), expanded: a.kebab.getAttribute('aria-expanded'),
                    cardRaised: a.card.classList.contains('menu-open') };
__click(list, a.kebab);
const afterClose = { open: isOpen(a), expanded: a.kebab.getAttribute('aria-expanded'),
                     cardRaised: a.card.classList.contains('menu-open') };
out({ afterOpen, afterClose });
""")
        assert result["afterOpen"] == {"open": True, "expanded": "true", "cardRaised": True}
        assert result["afterClose"] == {"open": False, "expanded": "false", "cardRaised": False}

    def test_opening_one_closes_the_other(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
__click(list, a.kebab);
__click(list, b.kebab);
out({ aOpen: isOpen(a), bOpen: isOpen(b),
      aExpanded: a.kebab.getAttribute('aria-expanded'),
      bExpanded: b.kebab.getAttribute('aria-expanded'),
      aRaised: a.card.classList.contains('menu-open') });
""")
        assert result == {"aOpen": False, "bOpen": True, "aExpanded": "false",
                          "bExpanded": "true", "aRaised": False}

    def test_clicking_an_item_closes_but_still_runs_the_legacy_handler(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
(async () => {
    __click(list, a.kebab);
    __click(list, a.items['btn-toggle']);   // real .btn-toggle handler is bound here
    await new Promise(r => setTimeout(r, 10));
    out({ open: isOpen(a), raised: a.card.classList.contains('menu-open'),
          toasts: __toasts.map(t => t.message) });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["open"] is False
        assert result["raised"] is False
        # The account-actions .btn-toggle handler ran untouched
        assert result["toasts"] == ["Account disabled"]

    def test_reauth_row_starts_the_targeted_reauth_flow(self, tmp_path):
        """The kebab Re-auth row must re-auth THIS account, like the token pill does.

        Regression: the row called startAddAccountFlow(), the untargeted
        add-account flow. With no account identity the browser launcher falls
        back to an incognito window (no login hint, no per-account profile)
        and the OAuth callback can create a duplicate row instead of updating
        the one the user clicked. The pill handler already routed through
        startReauthFlow(id, email); the menu row must do the same.
        """
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
(async () => {
    const calls = { reauth: [], add: [] };
    global.startReauthFlow = (id, email) => { calls.reauth.push([id, email]); };
    global.startAddAccountFlow = () => { calls.add.push(true); };
    global.Swal = { fire: async () => ({ isConfirmed: true }) };
    a.items['btn-reauth'].setAttribute('data-email', 'one@x.com');
    __click(list, a.kebab);
    __click(list, a.items['btn-reauth']);
    await new Promise(r => setTimeout(r, 10));
    out({ calls, open: isOpen(a) });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["calls"]["reauth"] == [["1", "one@x.com"]]
        assert result["calls"]["add"] == []
        assert result["open"] is False

    def test_reauth_row_cancel_starts_nothing(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
(async () => {
    const calls = { reauth: [], add: [] };
    global.startReauthFlow = (id, email) => { calls.reauth.push([id, email]); };
    global.startAddAccountFlow = () => { calls.add.push(true); };
    global.Swal = { fire: async () => ({ isConfirmed: false }) };
    __click(list, a.kebab);
    __click(list, a.items['btn-reauth']);
    await new Promise(r => setTimeout(r, 10));
    out({ calls });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["calls"] == {"reauth": [], "add": []}

    def test_item_handler_stop_propagation_cannot_strand_the_menu(self, tmp_path):
        # .btn-edit-label calls e.stopPropagation(); the close listener runs in
        # the capture phase precisely so that cannot leave the menu open.
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
(async () => {
    __click(list, a.kebab);
    const ev = __click(list, a.items['btn-edit-label']);
    await new Promise(r => setTimeout(r, 10));
    out({ stopped: ev._stopped, open: isOpen(a) });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["stopped"] is True, "the legacy handler still stops propagation"
        assert result["open"] is False

    def test_clicking_inside_the_metadata_header_closes_it(self, tmp_path):
        """Any click inside the panel dismisses the menu, header included.

        The metadata header is non-interactive text, not a menu item, so this is
        worth stating out loud: dismiss-on-any-in-panel-click is the INTENDED
        contract, because that is what a native menu does. The list-level capture
        handler closes on `target.closest('.account-menu')` without checking
        whether the click landed on a `[role="menuitem"]`, so this pins that
        deliberate choice rather than an accident of the selector.
        """
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
__click(list, a.kebab);
__click(list, a.header);
out({ open: isOpen(a) });
""")
        assert result["open"] is False

    def test_outside_click_that_stops_propagation_still_closes(self, tmp_path):
        """The real-world outside click, not a bare <div>.

        test_outside_click_closes below clicks an element with no listeners of
        its own, so it passes with the close bound on either phase. The per-card
        ``.btn-refresh-single`` handler calls e.stopPropagation(), which kills the
        bubble half of the event: with a bubble-phase close listener, opening card
        A's menu and then clicking card B's refresh icon left the menu open AND
        card A carrying .menu-open (z-index 40) over its neighbour. The close
        listener is bound in the CAPTURE phase precisely so this cannot happen.
        """
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
(async () => {
    __click(list, a.kebab);
    const openBefore = isOpen(a);
    const ev = __click(list, b.refresh);      // other card's refresh-usage icon
    await new Promise(r => setTimeout(r, 10));
    out({ openBefore, stopped: ev._stopped, open: isOpen(a),
          raised: a.card.classList.contains('menu-open'),
          expanded: a.kebab.getAttribute('aria-expanded') });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["openBefore"] is True
        assert result["stopped"] is True, "the refresh handler still stops propagation"
        assert result["open"] is False, "menu must close on an outside click that stops propagation"
        assert result["raised"] is False, "the stale card must not keep z-index 40"
        assert result["expanded"] == "false"

    def test_outside_click_closes(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
__click(list, a.kebab);
const other = __makeEl('div');
__body.appendChild(other);
__click(list, other);
out({ open: isOpen(a), expanded: a.kebab.getAttribute('aria-expanded'),
      raised: a.card.classList.contains('menu-open') });
""")
        assert result == {"open": False, "expanded": "false", "raised": False}

    def test_escape_closes_and_returns_focus(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
__click(list, a.kebab);
__keydown(list, a.items['btn-reauth'], 'Escape');
out({ open: isOpen(a), focused: document.activeElement === a.kebab,
      expanded: a.kebab.getAttribute('aria-expanded') });
""")
        assert result == {"open": False, "focused": True, "expanded": "false"}

    def test_arrow_keys_move_focus_and_wrap(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
const order = ['btn-copy-cmd', 'btn-edit-label', 'btn-reauth', 'btn-toggle', 'btn-delete'];
const where = () => {
    const hit = order.find(c => a.items[c] === document.activeElement);
    return hit || null;
};
__click(list, a.kebab);
a.kebab.focus();
__keydown(list, a.kebab, 'ArrowDown');
const first = where();
__keydown(list, document.activeElement, 'ArrowDown');
const second = where();
__keydown(list, document.activeElement, 'ArrowUp');
const back = where();
__keydown(list, document.activeElement, 'ArrowUp');
const wrappedUp = where();
__keydown(list, document.activeElement, 'ArrowDown');
const wrappedDown = where();
const ev = __keydown(list, document.activeElement, 'ArrowDown');
out({ first, second, back, wrappedUp, wrappedDown, prevented: ev.defaultPrevented });
""")
        assert result["first"] == "btn-copy-cmd"
        assert result["second"] == "btn-edit-label"
        assert result["back"] == "btn-copy-cmd"
        assert result["wrappedUp"] == "btn-delete", "ArrowUp from the first item wraps to the last"
        assert result["wrappedDown"] == "btn-copy-cmd"
        assert result["prevented"] is True, "arrow keys must not scroll the page"

    def test_running_an_item_returns_focus_to_the_button(self, tmp_path):
        """The row that had the focus is hidden when the menu closes. Without
        this, a keyboard user starts again at the top of the page."""
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
__click(list, a.kebab);
__keydown(list, a.kebab, 'ArrowDown');
__click(list, a.items['btn-toggle']);
out({ open: isOpen(a), focused: document.activeElement === a.kebab });
""")
        assert result == {"open": False, "focused": True}

    def test_space_runs_a_link_row_as_it_runs_a_button_row(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
const link = __makeEl('a');
link.setAttribute('class', 'account-menu-item');
link.setAttribute('role', 'menuitem');
let clicks = 0;
link.click = () => { clicks++; };
a.menu.appendChild(link);
__click(list, a.kebab);
const onLink = __keydown(list, link, ' ').defaultPrevented;
const onButton = __keydown(list, a.items['btn-toggle'], ' ').defaultPrevented;
out({ clicks, onLink, onButton });
""")
        # A button gets its own click from the browser: a second one would toggle twice.
        assert result == {"clicks": 1, "onLink": True, "onButton": False}

    def test_arrow_keys_ignored_when_no_menu_is_open(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
__keydown(list, a.items['btn-copy-cmd'], 'ArrowDown');
out({ focused: document.activeElement === null });
""")
        assert result["focused"] is True


# ---------------------------------------------------------------------------
# The side that the menu opens to
# ---------------------------------------------------------------------------

class TestMenuPlacement:
    # A 28 px button and a menu with its 4 px gap.
    @pytest.mark.parametrize("top, menu, viewport, side", [
        (100, 300, 900, "down"),
        (568, 300, 900, "down"),  # 304 px below: it fits exactly
        (569, 300, 900, "up"),    # one pixel less
        (20, 300, 200, "down"),   # it fits on neither side: more room below
        (150, 300, 200, "up"),    # it fits on neither side: more room above
    ])
    def test_the_side_with_room(self, tmp_path, top, menu, viewport, side):
        assert _run_behavior(tmp_path, f"""
out({{ side: accountMenuPlacement({{ top: {top}, bottom: {top + 28} }}, {menu}, {viewport}) }});
""") == {"side": side}

    def test_the_open_menu_takes_its_side_at_open_and_again_on_a_resize(self, tmp_path):
        result = _run_behavior(tmp_path, _TWO_CARDS + r"""
const up = (c) => c.menu.classList.contains('opens-up');
let bTop = 850;
a.kebab.getBoundingClientRect = () => ({ top: 100, bottom: 128 });
b.kebab.getBoundingClientRect = () => ({ top: bTop, bottom: bTop + 28 });
// A hidden menu has no height: the side is decided after it shows.
for (const c of [a, b]) Object.defineProperty(c.menu, 'offsetHeight', { get: () => (isOpen(c) ? 300 : 0) });
const resize = (h) => { window.innerHeight = h; __winListeners.resize.forEach((cb) => cb()); };
__click(list, a.kebab);
const first = up(a);
__click(list, b.kebab);
const last = up(b);
resize(1400);
const taller = up(b);
resize(900);
const back = up(b);
__click(list, b.kebab);           // close, scroll, open again
bTop = 100;
__click(list, b.kebab);
out({ first, last, taller, back, reopened: up(b) });
""")
        assert result == {"first": False, "last": True, "taller": False, "back": True, "reopened": False}


class TestUsagePageLink:
    def test_the_first_row_is_a_link_that_opens_in_a_new_tab(self, tmp_path):
        html = _run_render(tmp_path, """
providerUsageUrl = (p) => (p === 'claude' ? 'https://claude.example/usage?a=1&b="2"' : '');
out({ claude: renderActionButtons({ id: 1, email: 'a@x.com', provider: 'claude', is_active: true }),
      antigravity: renderActionButtons({ id: 2, email: 'b@x.com', provider: 'antigravity', is_active: true }) });
""")
        panel = _menu_panel(html["claude"])
        link = panel[panel.index("<a "):panel.index("</a>")]
        assert 'href="https://claude.example/usage?a=1&amp;b=&quot;2&quot;"' in link
        assert 'target="_blank"' in link and 'rel="noopener noreferrer"' in link
        assert 'role="menuitem"' in link and ">Usage page<" in link
        assert panel.index("<a ") < panel.index("btn-copy-cmd")
        assert "<a " not in html["antigravity"] and "Usage page" not in html["antigravity"]


# ---------------------------------------------------------------------------
# Stylesheet
# ---------------------------------------------------------------------------

class TestStyles:
    def test_attention_dot_and_raised_card_rules_exist(self):
        css = STYLE_CSS.read_text(encoding="utf-8")
        assert ".account-menu-dot {" in css
        dot = css[css.index(".account-menu-dot {"):]
        dot = dot[:dot.index("}")]
        assert "position: absolute" in dot
        assert "width: 6px" in dot and "height: 6px" in dot
        assert "box-shadow" not in dot, "a solid dot, never a colored glow"
        # A disabled card's opacity opens a stacking context; the open card is
        # raised so the panel still paints over the next card in the grid.
        assert ".provider-card.menu-open {" in css
        raised = css[css.index(".provider-card.menu-open {"):]
        raised = raised[:raised.index("}")]
        assert "z-index" in raised and "position: relative" in raised

    def test_menu_css_has_no_slop_tells(self):
        css = STYLE_CSS.read_text(encoding="utf-8")
        block = css[css.index("/* Account overflow (kebab) menu"):css.index("/* Delete confirmation inline */")]
        for banned in ("backdrop-filter", "blur(", "gradient", "border-left"):
            assert banned not in block, f"banned design tell in menu CSS: {banned}"

    def test_account_cards_carry_no_colored_edge_accent(self):
        """No colored left/top border on the account cards, ever.

        A colored edge stripe on a card is the most recognizable AI-design tell,
        and the lavender it used (#a78bfa) is a second one. Provider identity is
        carried by the labeled chip providerBadge() renders in the card header
        (a glyph plus the word "Claude" or "Codex"), so the stripe was redundant
        decoration on top of an explicit label. The card keeps the uniform 1px
        `border border-slate-700` from its Tailwind classes on all four sides.

        Scoped to .provider-card rules so the load-bearing
        .provider-card.menu-open stacking rule is still free to exist (it is
        asserted separately above).
        """
        css = STYLE_CSS.read_text(encoding="utf-8")
        banned_props = (
            "border-left", "border-top",
            "border-inline-start", "border-block-start",
        )
        for selector, body in re.findall(r"([^{}]*)\{([^{}]*)\}", css):
            if ".provider-card" not in selector:
                continue
            for prop in banned_props:
                assert prop not in body, (
                    f"colored edge accent is back on `{selector.strip()}`: {prop}"
                )
            assert "border-color" not in body, (
                f"provider brand color must not paint a card border: {selector.strip()}"
            )


class TestUsageBlockBadgeWiring:
    def test_card_header_carries_the_usage_block_badge(self, tmp_path):
        # The harness stubs the badge helper; this pins that the card header
        # calls it with the account and places its HTML.
        html = _run_render(
            tmp_path,
            "renderUsageBlockBadge = (a) => a.usage_block ? '<span data-stub=\\'block\\'></span>' : '';\n"
            "out({ html: renderAccountCard({id: 2, email: 'c@x.com', provider: 'codex', "
            "is_active: true, validation_status: 'valid', priority: 0, "
            "usage_block: {reason: 'limit_reached'}}, 0, 1) });",
        )["html"]
        assert "data-stub='block'" in html
        assert html.index("data-stub='block'") < html.index("data-usage-container")


# ---------------------------------------------------------------------------
# Authorize Claude Code Token row (DCR U-3)
#
# A switch the engine refused with CC_REAUTH_REQUIRED tells the user to
# authorize the Claude Code token again. The CC Token pill is clickable only
# while it looks unhealthy, and the refusal happens exactly when it looks
# healthy (a live access token or a refresh token on the row), so the menu
# needs a row that is always there for a Claude account.
# ---------------------------------------------------------------------------

_CC_ROW_CARD = r"""
const list = __makeEl('div');
list.id = 'accounts-list';
__body.appendChild(list);
const a = __buildCard(1);
const ccRow = __makeEl('button');
ccRow.setAttribute('class', 'btn-authorize-cc account-menu-item');
ccRow.setAttribute('role', 'menuitem');
ccRow.setAttribute('data-id', '1');
ccRow.setAttribute('data-email', 'one@x.com');
a.menu.appendChild(ccRow);
list.appendChild(a.card);
bindAccountEvents();
const isOpen = (c) => !c.menu.classList.contains('hidden');
const calls = { cc: [], reauth: [], dialogs: [] };
global.startCcAuthFlow = (id, email) => { calls.cc.push([id, email]); };
global.startReauthFlow = (id, email) => { calls.reauth.push([id, email]); };
"""


class TestAuthorizeClaudeCodeTokenRow:
    def test_claude_menu_offers_the_row_with_its_handler_data(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path, id=12, email="z@x.com"))
        row = _item(panel, "btn-authorize-cc")
        assert row is not None
        assert ">Authorize Claude Code Token<" in row
        assert 'data-id="12"' in row and 'data-email="z@x.com"' in row
        assert 'role="menuitem"' in row
        assert 'stroke="currentColor" viewBox="0 0 24 24"' in row, "stroke icon, no emoji"

    def test_the_rendered_class_is_the_class_the_handler_binds(self, tmp_path):
        """A substring match cannot see a renamed class: compare exact tokens
        of the rendered row against the selector account-actions.js binds."""
        row = _item(_menu_panel(_actions(tmp_path)), "btn-authorize-cc")
        classes = re.search(r'class="([^"]+)"', row).group(1).split()
        source = ACCOUNT_ACTIONS_JS.read_text(encoding="utf-8")
        bound = re.findall(r"querySelectorAll\('\.(btn-authorize-cc[\w-]*)'\)", source)
        assert bound == ["btn-authorize-cc"], bound
        assert bound[0] in classes, classes

    def test_row_is_there_whatever_the_token_state(self, tmp_path):
        for acct in (
            {"validation_status": "valid", "has_cc_token": True, "has_cc_refresh_token": True},
            {"validation_status": "valid", "has_cc_token": False},
            {"validation_status": "invalid"},
            {"is_active": False},
        ):
            assert "btn-authorize-cc" in _menu_panel(_actions(tmp_path, **acct)), acct

    def test_codex_menu_has_no_row(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path, provider="codex"))
        assert "btn-authorize-cc" not in panel
        assert "Claude Code" not in panel

    def test_row_sits_after_reauth_and_reauth_stays_single(self, tmp_path):
        panel = _menu_panel(_actions(tmp_path))
        assert panel.index("btn-reauth") < panel.index("btn-authorize-cc") < panel.index("btn-toggle")
        assert panel.count("btn-reauth") == 1
        assert panel.count("btn-authorize-cc") == 1
        assert ">Re-auth<" in panel

    def test_the_two_rows_say_how_they_differ(self, tmp_path):
        """Two rows that both 'authorize' must not read as the same control."""
        panel = _menu_panel(_actions(tmp_path))
        reauth = _item(panel, "btn-reauth")
        cc_row = _item(panel, "btn-authorize-cc")
        reauth_title = re.search(r'title="([^"]+)"', reauth).group(1)
        cc_title = re.search(r'title="([^"]+)"', cc_row).group(1)
        assert "sign in to this account again" in reauth_title.lower()
        assert "usage token" in reauth_title and "Claude Code token" in reauth_title
        assert "only the claude code token" in cc_title.lower()
        assert "sign-in stays the same" in cc_title
        for title in (reauth_title, cc_title):
            assert "\u2014" not in title

    def test_row_is_not_on_the_card_face(self, tmp_path):
        html = _actions(tmp_path)
        assert "btn-authorize-cc" not in html[:html.index('<div class="account-menu-wrap')]

    def test_click_confirms_then_starts_the_cc_flow_for_this_account(self, tmp_path):
        result = _run_behavior(tmp_path, _CC_ROW_CARD + r"""
(async () => {
    global.Swal = { fire: async (opts) => { calls.dialogs.push(opts.title); return { isConfirmed: true }; } };
    __click(list, a.kebab);
    __click(list, ccRow);
    await new Promise(r => setTimeout(r, 10));
    out({ calls, open: isOpen(a) });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["calls"]["dialogs"] == ["Authorize Claude Code Token?"]
        assert result["calls"]["cc"] == [["1", "one@x.com"]]
        assert result["calls"]["reauth"] == []
        assert result["open"] is False

    def test_cancel_starts_nothing(self, tmp_path):
        result = _run_behavior(tmp_path, _CC_ROW_CARD + r"""
(async () => {
    global.Swal = { fire: async () => ({ isConfirmed: false }) };
    __click(list, ccRow);
    await new Promise(r => setTimeout(r, 10));
    out({ calls });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["calls"]["cc"] == [] and result["calls"]["reauth"] == []

    def test_a_running_action_blocks_the_row(self, tmp_path):
        result = _run_behavior(tmp_path, _CC_ROW_CARD + r"""
(async () => {
    let dialogs = 0;
    global.Swal = { fire: async () => { dialogs++; return { isConfirmed: true }; } };
    window.jackedState._accountActionInFlight = true;
    __click(list, ccRow);
    await new Promise(r => setTimeout(r, 10));
    out({ calls, dialogs, toasts: __toasts.map(t => t.message) });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["dialogs"] == 0
        assert result["calls"]["cc"] == []
        assert result["toasts"] == ["Another action is in progress"]

    def test_an_action_that_starts_during_the_dialog_wins(self, tmp_path):
        result = _run_behavior(tmp_path, _CC_ROW_CARD + r"""
(async () => {
    global.Swal = { fire: async () => {
        window.jackedState._accountActionInFlight = true;
        return { isConfirmed: true };
    } };
    __click(list, ccRow);
    await new Promise(r => setTimeout(r, 10));
    out({ calls, toasts: __toasts.map(t => t.message) });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        assert result["calls"]["cc"] == []
        assert result["toasts"] == ["Another action started. Try again."]
