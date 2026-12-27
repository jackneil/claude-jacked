"""The dashboard shows the same agent state as `jacked agents list` (#405i).

The Installations card names in amber each agent and command that is off,
because a default install turns them all on. Eight agents are optional now, so
without the ``optional`` flag of the API every machine would show a warning.
The tests send the real answer of a route to the real script, through node.
"""

import json
import shutil
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from jacked import agent_catalog
from jacked.api.routes import features, system
from tests.unit.test_web_js_features_split import _STUB_JS, UTILS_JS
from tests.unit.test_web_js_swap_ui import WEB_JS

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


OPTIONAL = len(agent_catalog.shipped_names(agent_catalog.DATA_ROOT)) - len(agent_catalog.CORE_AGENTS)


@pytest.fixture
def client(tmp_path, monkeypatch):
    claude = tmp_path / ".claude"
    monkeypatch.setattr(features, "CLAUDE_DIR", claude)
    monkeypatch.setattr(features, "SETTINGS_JSON", claude / "settings.json")
    monkeypatch.setattr(features, "CLAUDE_MD", claude / "CLAUDE.md")
    app = FastAPI()
    for router in (system.router, features.router):
        app.include_router(router, prefix="/api")
    return TestClient(app)


def _render(tmp_path, scripts, expression):
    """The text that `expression` gives with the dashboard scripts loaded."""
    script = tmp_path / "page.js"
    script.write_text("\n".join([
        _STUB_JS,
        UTILS_JS.read_text(encoding="utf-8"),
        *((WEB_JS / "components" / name).read_text(encoding="utf-8") for name in scripts),
        f"process.stdout.write({expression});",
    ]), encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _card(tmp_path, client):
    install = client.get("/api/installations/overview").json()["global_install"]
    install["commands"] = []
    return _render(tmp_path, ["installations.js"], f"renderGlobalInstallationCard({json.dumps(install)})")


def test_the_card_warns_about_a_core_agent_that_is_off_and_only_counts_the_optional_ones(tmp_path, client):
    agent_catalog.switch(tmp_path, agent_catalog.DATA_ROOT, "double-check-reviewer", True)

    card = _card(tmp_path, client)

    assert "1 off: Pr Workflow Checker<" in card
    assert f"{OPTIONAL} optional, not installed" in card
    # Settings agrees: on with no file shows as off, so one click restores the file.
    shown = {a["name"]: a["installed"] for a in client.get("/api/features").json()["agents"]}
    assert shown["pr-workflow-checker"] is False and shown["double-check-reviewer"] is True


def test_a_file_of_the_users_own_does_not_show_as_an_agent_that_is_on(tmp_path, client):
    """Both routes read "the file exists". So a copy that an upgrade kept showed
    as on in the dashboard and as off in `jacked agents list`."""
    for name in agent_catalog.CORE_AGENTS:
        agent_catalog.switch(tmp_path, agent_catalog.DATA_ROOT, name, True)
    (tmp_path / ".claude" / "agents" / "readme-maintainer.md").write_text("mine\n", encoding="utf-8")

    agents = client.get("/api/features").json()["agents"]
    table = _render(tmp_path, ["settings.js", "feature-table.js"], f"renderFeatureTable({json.dumps(agents)}, 'agents')")
    rows = {row.split('data-name="')[1].split('"')[0]: row for row in table.split('class="feature-table-row')[1:]}

    mine, core = rows["readme-maintainer"], rows["double-check-reviewer"]
    assert "your own copy" in mine and " checked>" not in mine and ">core<" not in mine
    assert "your own copy" not in core and " checked>" in core and ">core<" in core
    assert f"{OPTIONAL} optional, not installed" in _card(tmp_path, client)
