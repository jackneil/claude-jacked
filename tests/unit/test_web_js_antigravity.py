"""Node unit tests for antigravity-add-flow.js, grok-add-flow.js, antigravity-plugins.js."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS_DIR = ROOT / "jacked" / "data" / "web" / "js" / "components"
ADD_FLOW_JS = JS_DIR / "antigravity-add-flow.js"
GROK_FLOW_JS = JS_DIR / "grok-add-flow.js"
PLUGINS_JS = JS_DIR / "antigravity-plugins.js"


@pytest.mark.parametrize("js_file", [ADD_FLOW_JS, GROK_FLOW_JS, PLUGINS_JS], ids=lambda p: p.name)
def test_antigravity_js_syntax(js_file):
    proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_antigravity_add_flow_and_ws_dispatch(tmp_path):
    script = tmp_path / "run_add.js"
    script.write_text(f"""
const fs = require('fs');
const vm = require('vm');
const calls = {{ post: [], toasts: [], refreshed: 0 }};
const slot = {{ textContent: '', children: [], appendChild(c) {{ this.children.push(c); }} }};
const ctx = {{
    document: {{
        getElementById(id) {{ return id === 'oauth-flow-status' ? slot : null; }},
        createElement(tag) {{ return {{ tag, className: '', children: [], appendChild(c) {{ this.children.push(c); }} }}; }},
        createTextNode(t) {{ return {{ text: t }}; }},
    }},
    api: {{
        async post(path) {{
            calls.post.push(path);
            if (path.includes('add')) return {{ imported: true, email: 'a@gmail.com' }};
            return {{ profile_login: true, message: 'Sign in opened' }};
        }},
    }},
    showToast(msg, kind) {{ calls.toasts.push([msg, kind]); }},
    async refreshAndRender() {{ calls.refreshed++; }},
    module: undefined,
}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(ADD_FLOW_JS))}, 'utf8'), ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(GROK_FLOW_JS))}, 'utf8'), ctx);
(async () => {{
    await ctx.startAddAntigravityFlow();
    await ctx.startReauthAntigravityFlow(7, 'a@gmail.com');
    await ctx.handleProviderLoginFinished({{ payload: {{ provider: 'antigravity', ok: true, message: 'Done!' }} }});
    console.log(JSON.stringify(calls));
}})().catch(e => {{ console.error(e); process.exit(1); }});
""", encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip())
    assert data["post"] == ["/api/auth/accounts/add?provider=antigravity", "/api/auth/accounts/7/reauth"]
    assert data["refreshed"] == 2
    assert any("a@gmail.com" in m for m, _ in data["toasts"])
    assert any(m == "Done!" for m, _ in data["toasts"])


def test_antigravity_plugins_rendering(tmp_path):
    script = tmp_path / "run_plugins.js"
    script.write_text(f"""
const fs = require('fs');
const vm = require('vm');
const ctx = {{
    escapeHtml(s) {{ return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }},
    api: {{
        async get() {{
            return {{
                passerjack: {{ hooks_present: true, hooks_enabled: true, hooks_events: ['SessionStart', 'Stop'] }},
                plugins: [{{ id: 'pj', name: 'PasserJack', description: 'Bridge', enabled: true }}],
            }};
        }},
    }},
    showToast() {{}},
    module: undefined,
}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync({json.dumps(str(PLUGINS_JS))}, 'utf8'), ctx);
const container = {{ innerHTML: '', querySelectorAll() {{ return []; }}, querySelector() {{ return null; }} }};
(async () => {{
    await ctx.renderAntigravityPluginsSection(container);
    console.log(container.innerHTML);
}})().catch(e => {{ console.error(e); process.exit(1); }});
""", encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, proc.stderr
    html = proc.stdout
    assert "PasserJack hooks active" in html
    assert "SessionStart, Stop" in html
    assert "Import Claude Plugins" in html
    assert 'data-plugin="pj"' in html
