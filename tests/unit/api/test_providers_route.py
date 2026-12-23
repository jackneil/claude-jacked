"""``GET /api/providers`` and the provider catalog it reads."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from jacked import providers
from jacked.api.routes import providers as providers_route


def test_every_provider_constant_has_a_catalog_entry():
    """A provider added as a constant only would be missing from the API, and
    the app that hosts the dashboard would never offer it."""
    constants = {
        value for name, value in vars(providers).items() if name.isupper() and isinstance(value, str)
    }
    ids = [provider.id for provider in providers.CATALOG]

    assert set(ids) == constants
    assert len(ids) == len(set(ids))


def test_the_answer_names_each_provider_and_gives_no_path(monkeypatch):
    found = {"claude": "/home/someone/.local/bin/claude", "agy": "/opt/agy"}
    monkeypatch.setattr(providers_route, "find_bin", found.get)
    app = FastAPI()
    app.include_router(providers_route.router, prefix="/api")

    assert TestClient(app).get("/api/providers").json() == {
        "providers": [
            {"id": "claude", "name": "Claude Code", "bin": "claude",
             "usage_url": "https://claude.ai/settings/usage", "installed": True},
            {"id": "codex", "name": "Codex", "bin": "codex",
             "usage_url": "https://chatgpt.com/settings/usage", "installed": False},
            {"id": "grok", "name": "Grok Build", "bin": "grok",
             "usage_url": "https://grok.com/dashboard/usage", "installed": False},
            {"id": "antigravity", "name": "Antigravity", "bin": "agy",
             "usage_url": None, "installed": True},
        ]
    }


def test_the_dashboard_app_serves_the_route():
    from jacked.api.main import app

    assert "/api/providers" in {getattr(route, "path", None) for route in app.routes}
