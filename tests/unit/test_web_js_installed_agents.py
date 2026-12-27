"""The Installations card does not warn about an optional agent that is off (#405i).

The card names in amber each agent and command that is off, because a default
install turns them all on. Eight agents are optional now, so without the
``optional`` flag of the API every machine would show a warning. The test sends
the real answer of the route to the real card, through node.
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


def test_the_card_warns_about_a_core_agent_that_is_off_and_only_counts_the_optional_ones(tmp_path, monkeypatch):
    claude = tmp_path / ".claude"
    monkeypatch.setattr(features, "CLAUDE_DIR", claude)
    monkeypatch.setattr(features, "SETTINGS_JSON", claude / "settings.json")
    monkeypatch.setattr(features, "CLAUDE_MD", claude / "CLAUDE.md")
    agent_catalog.switch(tmp_path, agent_catalog.DATA_ROOT, "double-check-reviewer", True)
    app = FastAPI()
    app.include_router(system.router, prefix="/api")
    install = TestClient(app).get("/api/installations/overview").json()["global_install"]
    install["commands"] = []

    script = tmp_path / "card.js"
    script.write_text("\n".join([
        _STUB_JS,
        UTILS_JS.read_text(encoding="utf-8"),
        (WEB_JS / "components" / "installations.js").read_text(encoding="utf-8"),
        f"process.stdout.write(renderGlobalInstallationCard({json.dumps(install)}));",
    ]), encoding="utf-8")
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30)

    assert proc.returncode == 0, proc.stderr
    assert "1 off: Pr Workflow Checker<" in proc.stdout
    optional = len(agent_catalog.shipped_names(agent_catalog.DATA_ROOT)) - len(agent_catalog.CORE_AGENTS)
    assert f"{optional} optional, not installed" in proc.stdout
