"""A re-auth code is drawn on the account card, not at the top of the page.

Add Account still uses the page banner: there is no card yet. The re-login
pill starts the same sign-in as the account menu.
"""

import json
import shutil
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web" / "js"
SLOT_JS = WEB / "components" / "account-auth-slot.js"
OAUTH_JS = WEB / "components" / "oauth-flows.js"
CODEX_JS = WEB / "components" / "codex-add-flow.js"
GROK_JS = WEB / "components" / "grok-add-flow.js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

HARNESS = r"""
function makeEl() {
    return {
        className: '', textContent: '', type: '', href: '', target: '', rel: '',
        hidden: false, value: '', disabled: false, isConnected: true,
        children: [], _attrs: {}, _listeners: {},
        appendChild(c) { c.parentNode = this; this.children.push(c); return c; },
        addEventListener(t, cb) { (this._listeners[t] = this._listeners[t] || []).push(cb); },
        setAttribute(k, v) { this._attrs[k] = v; },
        getAttribute(k) { return this._attrs[k]; },
        hasAttribute(k) { return k in this._attrs; },
        remove() {},
    };
}
function textAll(el) {
    if (!el) return '';
    return (el.textContent || '') + ' ' + (el.children || []).map(textAll).join(' ');
}
const page = makeEl();
page.id = 'oauth-flow-status';
const card = makeEl();
card._attrs['data-auth-for'] = '7';
const clicks = [];
global.document = {
    hidden: false,
    createElement: makeEl,
    createTextNode: (t) => ({ textContent: t, children: [] }),
    getElementById: (id) => id === 'oauth-flow-status' ? page : null,
    querySelector: (sel) => sel === '[data-auth-for="7"]' ? card : null,
    addEventListener: (type, fn) => { if (type === 'click') clicks.push(fn); },
    removeEventListener() {},
};
global.window = {
    jackedState: {},
    location: { hostname: 'localhost' },
    addEventListener() {},
    removeEventListener() {},
};
global.setInterval = () => 1;
global.clearInterval = () => {};
global.api = { post: async () => ({}), get: async () => ({ status: 'pending' }) };
global.refreshAndRender = async () => {};
global.showToast = () => {};
global.isRemoteDashboard = () => false;
const out = (o) => process.stdout.write('\n' + JSON.stringify(o) + '\n');
"""


def _run(tmp_path, sources, snippet):
    script = tmp_path / "auth-slot.js"
    body = HARNESS + "\n" + "\n".join(path.read_text(encoding="utf-8") for path in sources) + "\n" + snippet
    script.write_text(body, encoding="utf-8")
    import subprocess
    proc = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert proc.returncode == 0, f"node failed:\nstderr={proc.stderr}\nstdout={proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


@needs_node
def test_codex_reauth_puts_the_code_on_the_account_card(tmp_path):
    result = _run(tmp_path, [SLOT_JS, OAUTH_JS, CODEX_JS], r"""
(async () => {
    global.api.post = async (path) => {
        posts = [path];
        return {
            profile_login: true, provider: 'codex', user_code: 'ZX9K-7QWER',
            verification_url: 'https://auth.openai.com/codex/device',
            message: 'Finish the Codex sign-in.',
        };
    };
    let posts = [];
    await startCodexReauthFlow('7', 'c@x.com');
    out({ posts, card: textAll(card), page: textAll(page) });
    process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
""")
    assert result["posts"] == ["/api/auth/accounts/7/reauth"]
    assert "ZX9K-7QWER" in result["card"]
    assert "Copy code" in result["card"]
    assert "ZX9K-7QWER" not in result["page"]
    assert result["page"].strip() == ""


@needs_node
def test_adding_a_codex_account_still_uses_the_page_banner(tmp_path):
    result = _run(tmp_path, [SLOT_JS, OAUTH_JS, CODEX_JS], r"""
(async () => {
    global.api.post = async () => ({
        profile_login: true, provider: 'codex', user_code: 'ABCD-EFGH',
        verification_url: 'https://auth.openai.com/codex/device',
        message: 'Finish the Codex sign-in.',
    });
    await startAddCodexFlow({ newLogin: true });
    out({ card: textAll(card).trim(), page: textAll(page) });
    process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
""")
    assert "ABCD-EFGH" in result["page"]
    assert result["card"] == ""


@needs_node
def test_claude_reauth_puts_the_paste_field_on_the_account_card(tmp_path):
    result = _run(tmp_path, [SLOT_JS, OAUTH_JS], r"""
(async () => {
    global.api.post = async () => ({
        flow_id: 'f1', auth_url: 'https://claude.ai/oauth/authorize', mode: 'manual',
        target_email: 'a@b.com',
    });
    await startReauthFlow(7, 'a@b.com');
    out({ card: textAll(card), page: textAll(page).trim() });
    process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
""")
    assert "paste it below" in result["card"]
    assert "Submit code" in result["card"]
    assert "a@b.com" in result["card"]
    assert result["page"] == ""


@needs_node
def test_grok_reauth_puts_the_one_time_code_on_the_account_card(tmp_path):
    result = _run(tmp_path, [SLOT_JS, OAUTH_JS, CODEX_JS, GROK_JS], r"""
(async () => {
    global.api.post = async (path) => ({
        profile_login: true, provider: 'grok', user_code: 'ABCD-EFGH',
        verification_url: 'https://accounts.x.ai/oauth2/device?user_code=ABCD-EFGH',
        message: 'Finish signing in to Grok in your browser.',
    });
    await startGrokReauthFlow('7', 'g@x.com');
    const afterRequest = { card: textAll(card), page: textAll(page).trim() };
    card.textContent = '';
    card.children = [];
    rememberAuthFlowAccount('grok', null);
    handleGrokLoginCode({ payload: {
        provider: 'grok', account_id: 7, user_code: 'ZX9K-7QWER',
        verification_url: 'https://accounts.x.ai/oauth2/device?user_code=ZX9K-7QWER',
    }});
    out({ afterRequest, late: { card: textAll(card), page: textAll(page).trim() } });
    process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
""")
    assert "ABCD-EFGH" in result["afterRequest"]["card"]
    assert "Open Grok sign-in" in result["afterRequest"]["card"]
    assert result["afterRequest"]["page"] == ""
    assert "ZX9K-7QWER" in result["late"]["card"]
    assert result["late"]["page"] == ""


@needs_node
def test_the_relogin_pill_starts_that_accounts_sign_in(tmp_path):
    result = _run(tmp_path, [SLOT_JS], r"""
const calls = [];
global.startCodexReauthFlow = (id, email) => calls.push([id, email]);
global.startGrokReauthFlow = (id, email) => calls.push(['grok', id, email]);
const pill = {
    getAttribute: (name) => ({ 'data-provider': 'codex', 'data-account-id': '7', 'data-email': 'c@x.com' })[name] || '',
};
clicks[0]({ target: { closest: (sel) => sel.indexOf('relogin') >= 0 ? pill : null } });
out({ calls, listeners: clicks.length });
process.exit(0);
""")
    assert result["listeners"] == 1
    assert result["calls"] == [["7", "c@x.com"]]
