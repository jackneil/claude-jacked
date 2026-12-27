"""Both panels that show the last install say what happened to the agents (#405i).

An upgrade from the tray or the dashboard prints nothing, so its record is the
only place that can say how to get an agent back. The test gives a record from
`Retired` to the real page script and the real dashboard script, through node.
The record lists no other change: a panel that opens only for a change hides
the lines about a copy that stayed.
"""

import json
import shutil
import subprocess

import pytest

from jacked.agent_catalog import Retired
from tests.unit.test_web_js_swap_ui import WEB_JS

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

_DOM = """
function node() {
  const n = {
    children: [], style: {}, own: '', id: '',
    classList: { add() {} }, setAttribute() {}, addEventListener() {}, remove() {},
    appendChild(c) { n.children.push(c); c.parentNode = n; return c; },
    insertBefore(c) { return n.appendChild(c); },
    removeChild(c) { n.children.splice(n.children.indexOf(c), 1); },
    get firstChild() { return n.children[0] || null; },
    get nextSibling() { return null; },
    set textContent(v) { n.own = String(v); n.children = []; },
    get textContent() { return [n.own, ...n.children.map(c => c.textContent)].join('\\n'); },
  };
  return n;
}
const body = node();
const byId = id => { const walk = n => n.id === id ? n : n.children.map(walk).find(Boolean); return walk(body) || null; };
for (const id of ['heading', 'meta', 'phases', 'banner']) body.appendChild(node()).id = id;
global.window = { parent: { postMessage() {} } };
global.document = { body, getElementById: byId, createElement: node, createTextNode: node };
global.localStorage = { getItem: () => null, setItem() {} };
global.setInterval = () => 1;
"""


def _page_script() -> str:
    page = (WEB_JS.parent / "update.html").read_text(encoding="utf-8")
    script = page.split("<script>", 1)[1].split("</script>", 1)[0]  # our own page: one inline script
    return script.replace("    tick();\n    pollHandle", "    pollHandle")  # no poll in this test


PANELS = {
    "update page": (_page_script, "renderChangeSummary()"),
    "dashboard": (lambda: (WEB_JS / "components" / "install-summary.js").read_text(encoding="utf-8"),
                  "loadInstallSummary()"),
}


@pytest.mark.parametrize("panel", PANELS)
def test_a_panel_shows_each_line_about_the_agents(tmp_path, panel):
    source, call = PANELS[panel]
    record = Retired(removed=["a"], kept=["b"], failed=["c"]).record()
    summary = {"at": "now", "from_version": "1", "to_version": "2", "changes": {}, "retired_agents": record}
    script = tmp_path / "panel.js"
    script.write_text("\n".join([
        _DOM,
        f"const answer = {json.dumps({'summary': summary})};",
        "global.fetch = async () => ({ ok: true, json: async () => answer });",
        "global.api = { get: async () => answer };",
        source(),
        f"{call}.then(() => process.stdout.write(body.textContent));",
    ]), encoding="utf-8")

    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30)

    assert proc.returncode == 0, proc.stderr
    assert len(record["notes"]) == 3
    assert [line for line in proc.stdout.splitlines() if line in record["notes"]] == record["notes"]
