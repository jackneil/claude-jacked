"""Node VM regression tests for frontend memory-leak fixes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS_DIR = ROOT / "jacked" / "data" / "web" / "js"

LOGS_SERVER_JS = JS_DIR / "components" / "logs-server.js"
OAUTH_FLOWS_JS = JS_DIR / "components" / "oauth-flows.js"
SETTINGS_JS = JS_DIR / "components" / "settings.js"
USAGE_TRENDS_JS = JS_DIR / "components" / "usage-trends.js"
ACCOUNTS_GATE_JS = JS_DIR / "accounts-gate.js"


@pytest.mark.parametrize(
    "js_file",
    [LOGS_SERVER_JS, OAUTH_FLOWS_JS, SETTINGS_JS, USAGE_TRENDS_JS, ACCOUNTS_GATE_JS],
    ids=lambda p: p.name,
)
def test_leak_fixed_js_syntax(js_file):
    proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_logs_server_raf_queue_coalesces_bounds_and_resets(tmp_path):
    script = tmp_path / "run_logs_server.js"
    script.write_text(f"""
const fs = require('fs');
const vm = require('vm');
let rafCalls = 0, cancelCalls = 0, lastCb = null, appended = 0;
const outputEl = {{
    isConnected: true,
    children: [],
    textContent: '',
    scrollHeight: 100,
    scrollTop: 0,
    querySelector() {{ return null; }},
    appendChild(node) {{
        if (node && node._children) {{
            appended += node._children.length;
            for (const c of node._children) this.children.push(c);
        }} else {{
            this.children.push(node);
        }}
    }},
    removeChild(node) {{
        const i = this.children.indexOf(node);
        if (i >= 0) this.children.splice(i, 1);
    }},
}};
Object.defineProperty(outputEl, 'firstChild', {{ get() {{ return this.children[0] || null; }} }});
const ctx = {{
    document: {{
        getElementById(id) {{ return id === 'srv-log-output' ? outputEl : null; }},
        createElement(tag) {{ return {{ tag, className: '', dataset: {{}}, textContent: '', children: [], appendChild(c) {{ this.children.push(c); }} }}; }},
        createDocumentFragment() {{ return {{ _children: [], appendChild(c) {{ this._children.push(c); }} }}; }},
    }},
    requestAnimationFrame(cb) {{ rafCalls++; lastCb = cb; return rafCalls; }},
    cancelAnimationFrame() {{ cancelCalls++; }},
    escapeHtml(s) {{ return String(s); }},
}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(LOGS_SERVER_JS))}, 'utf8'), ctx);

// Push 2500 entries across 2 calls -> 1 rAF scheduled, capped at 2000 entries.
const batch1 = Array.from({{length: 1200}}, (_, i) => ({{level: 'INFO', msg: 'a' + i}}));
const batch2 = Array.from({{length: 1300}}, (_, i) => ({{level: 'INFO', msg: 'b' + i}}));
ctx._srvHandleWsEntries(batch1);
ctx._srvHandleWsEntries(batch2);
const pendingLen = vm.runInContext('_srvPendingEntries.length', ctx);
const rafAfterQueue = rafCalls;

// Resetting cancels pending rAF and clears queue without appending to DOM.
ctx._srvResetPending();
const pendingAfterReset = vm.runInContext('_srvPendingEntries.length', ctx);

// Queue 500 and flush -> renders once cleanly.
ctx._srvHandleWsEntries(batch1.slice(0, 500));
lastCb();
console.log(JSON.stringify({{ pendingLen, rafAfterQueue, cancelCalls, pendingAfterReset, appended }}));
""", encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip())
    assert data == {
        "pendingLen": 2000,
        "rafAfterQueue": 1,
        "cancelCalls": 1,
        "pendingAfterReset": 0,
        "appended": 500,
    }


def test_oauth_flow_cancel_removes_listeners_and_aborts_inflight_start(tmp_path):
    script = tmp_path / "run_oauth_cancel.js"
    script.write_text(f"""
const fs = require('fs');
const vm = require('vm');
const docSet = new Set();
const winSet = new Set();
let resolveStart = null, pollGets = 0, intervalCb = null;
const slot = {{ innerHTML: '', textContent: '', children: [], appendChild(c) {{ this.children.push(c); }} }};
const ctx = {{
    document: {{
        hidden: false,
        getElementById(id) {{ return id === 'oauth-flow-status' ? slot : null; }},
        createElement(tag) {{
            return {{
                tag, className: '', children: [], attributes: {{}},
                setAttribute(k, v) {{ this.attributes[k] = v; }},
                appendChild(c) {{ this.children.push(c); }},
                addEventListener() {{}},
            }};
        }},
        createTextNode(t) {{ return {{ text: t }}; }},
        addEventListener(ev, fn) {{ if (ev === 'visibilitychange') docSet.add(fn); }},
        removeEventListener(ev, fn) {{ if (ev === 'visibilitychange') docSet.delete(fn); }},
    }},
    window: {{
        location: {{ hostname: '127.0.0.1' }},
        jackedState: {{}},
        addEventListener(ev, fn) {{ if (ev === 'focus') winSet.add(fn); }},
        removeEventListener(ev, fn) {{ if (ev === 'focus') winSet.delete(fn); }},
    }},
    api: {{
        post() {{ return new Promise((res) => {{ resolveStart = res; }}); }},
        get() {{ pollGets++; return Promise.resolve({{ status: 'pending' }}); }},
    }},
    isRemoteDashboard() {{ return false; }},
    showToast() {{}},
    console,
    setInterval(fn) {{ intervalCb = fn; return 99; }},
    clearInterval() {{ intervalCb = null; }},
}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(OAUTH_FLOWS_JS))}, 'utf8'), ctx);
(async () => {{
    // 1) Cancel while start POST is still in flight -> aborts cleanly before polling starts.
    const p1 = ctx.runOAuthFlow({{
        startPath: '/api/auth/accounts/add',
        accent: 'blue',
        title: 'Sign in',
        messages: {{ startFailPrefix: 'Err: ', completedFallback: 'Done', errorPrefix: 'Err: ', expiredText: 'Exp', pollErrorPrefix: 'Err: ', pollTimeout: 'Timeout' }},
    }});
    ctx.window.jackedState._cancelOAuthFlow();
    resolveStart({{ flow_id: 'abc', auth_url: 'https://example.com' }});
    await p1;

    // 2) Cancel after polling starts -> removes visibilitychange & focus listeners.
    const p2 = ctx.runOAuthFlow({{
        startPath: '/api/auth/accounts/add',
        accent: 'blue',
        title: 'Sign in',
        messages: {{ startFailPrefix: 'Err: ', completedFallback: 'Done', errorPrefix: 'Err: ', expiredText: 'Exp', pollErrorPrefix: 'Err: ', pollTimeout: 'Timeout' }},
    }});
    resolveStart({{ flow_id: 'def', auth_url: 'https://example.com' }});
    await p2;
    const listenersWhilePolling = [docSet.size, winSet.size];
    ctx.window.jackedState._cancelOAuthFlow();

    // 3) Cancel while chained await refreshAndRender() is in flight -> chainTo never arms a 2nd poller.
    let resolveRefresh = null;
    ctx.api.get = () => {{ pollGets++; return Promise.resolve({{ status: 'completed', cc_flow_id: 'cc123', email: 'u@example.com' }}); }};
    ctx.refreshAndRender = () => new Promise((res) => {{ resolveRefresh = res; }});
    const p3 = ctx.runOAuthFlow({{
        startPath: '/api/auth/accounts/add',
        accent: 'blue',
        title: 'Sign in',
        messages: {{
            startFailPrefix: 'Err: ', completedFallback: 'Done', errorPrefix: 'Err: ',
            expiredText: 'Exp', pollErrorPrefix: 'Err: ', pollTimeout: 'Timeout',
            success: () => ({{ text: 'Signed in', duration: 3000 }}),
        }},
    }});
    resolveStart({{ flow_id: 'ghi', auth_url: 'https://example.com' }});
    await p3;
    const pollDone = intervalCb();
    await new Promise((r) => setTimeout(r, 0));
    ctx.window.jackedState._cancelOAuthFlow();
    resolveRefresh();
    await pollDone;
    console.log(JSON.stringify({{
        listenersWhilePolling,
        docListeners: docSet.size,
        winListeners: winSet.size,
        pollGets,
        hasPolling: ctx.window.jackedState.flowPolling != null,
        hasCancelHook: ctx.window.jackedState._cancelOAuthFlow != null,
    }}));
}})().catch(e => {{ console.error(e); process.exit(1); }});
""", encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip())
    assert data == {
        "listenersWhilePolling": [1, 1],
        "docListeners": 0,
        "winListeners": 0,
        "pollGets": 1,
        "hasPolling": False,
        "hasCancelHook": False,
    }


def test_settings_raw_editor_binds_listeners_once_and_trends_destroys_chart_and_gate_closes_menu(tmp_path):
    script = tmp_path / "run_settings_trends_gate.js"
    script.write_text(f"""
const fs = require('fs');
const vm = require('vm');
let inputAdds = 0, saveAdds = 0, revertAdds = 0, destroyed = 0, closedMenu = 0;
function makeEl(onAdd) {{
    return {{
        value: '',
        disabled: false,
        textContent: '',
        dataset: {{}},
        classList: {{ add() {{}}, remove() {{}} }},
        addEventListener() {{ onAdd(); }},
    }};
}}
const textarea = makeEl(() => inputAdds++);
const saveBtn = makeEl(() => saveAdds++);
const revertBtn = makeEl(() => revertAdds++);
const errorEl = makeEl(() => {{}});
const statusEl = makeEl(() => {{}});

let scanReady = true;
const ctx = {{
    document: {{
        getElementById(id) {{
            if (id === 'raw-settings-textarea') return textarea;
            if (id === 'btn-raw-save') return saveBtn;
            if (id === 'btn-raw-revert') return revertBtn;
            if (id === 'raw-json-error') return errorEl;
            if (id === 'raw-save-status') return statusEl;
            if (id === 'usage-trends-chart') return {{}};
            return null;
        }},
    }},
    window: {{ Chart: function() {{ this.destroy = () => {{ destroyed++; }}; }} }},
    Chart: function() {{ this.destroy = () => {{ destroyed++; }}; }},
    api: {{
        async get(url) {{
            if (url === '/api/claude-settings/raw') return {{ content: {{ a: 1 }} }};
            if (url === '/api/analytics/usage-scan-status') return {{ ready: scanReady }};
            return {{ summaries: [{{ date: '2026-12-01', input_tokens: 10 }}] }};
        }},
    }},
    ensureChartJs: async () => {{}},
    _usagePct: (v) => Math.round(v * 100),
    closeAccountMenu: () => {{ closedMenu++; }},
    clearTimeout,
}};
ctx.Chart = ctx.window.Chart;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(SETTINGS_JS))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(USAGE_TRENDS_JS))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(ACCOUNTS_GATE_JS))}, 'utf8'), ctx);
(async () => {{
    await ctx._loadRawEditor();
    await ctx._loadRawEditor();
    await ctx._loadRawEditor();

    const box = {{ innerHTML: '' }};
    await ctx.renderUsageTrends(box);
    scanReady = false;
    await ctx.renderUsageTrends(box); // early return must still destroy previous chart!

    ctx.forgetAccountsView();
    console.log(JSON.stringify({{ inputAdds, saveAdds, revertAdds, destroyed, closedMenu }}));
}})().catch(e => {{ console.error(e); process.exit(1); }});
""", encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip())
    assert data == {
        "inputAdds": 1,
        "saveAdds": 1,
        "revertAdds": 1,
        "destroyed": 1,
        "closedMenu": 1,
    }
