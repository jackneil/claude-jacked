"""GET /api/claude-settings/projects lists every project that jacked recorded.

The project-permissions list in the dashboard reads this route. The
installations overview stops at the 20 most recent projects, so an older
project could not be selected (G3-UI-1). This route has no limit, gives each
path with forward slashes, and reads no project folder on the disk.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from jacked.api.routes import permissions
from jacked.web.database import Database


def _client(db) -> TestClient:
    app = FastAPI()
    app.include_router(permissions.router, prefix="/api")
    app.state.db = db
    return TestClient(app)


def test_every_recorded_project_is_listed_past_the_overview_limit(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "jacked.db"))
    paths = [f"/work/project-{n:02d}" for n in range(25)]
    for n, path in enumerate(paths):
        # Half come from each activity table; one path is recorded twice.
        if n % 2:
            db.record_hook_execution("Stop", hook_name="h", repo_path=path, session_id=f"s{n}")
        else:
            db.record_command_usage("dc", repo_path=path, session_id=f"s{n}")
    db.record_hook_execution("Stop", hook_name="h", repo_path=paths[0], session_id="again")
    # A Windows writer can keep back slashes: the list gives forward slashes.
    db.record_hook_execution("Stop", hook_name="h", repo_path="C:\\work\\win", session_id="w")
    db.record_hook_execution("Stop", hook_name="h", repo_path="C:/work/win", session_id="w2")
    db.record_hook_execution("Stop", hook_name="h", repo_path="", session_id="empty")
    db.record_hook_execution("Stop", hook_name="h", repo_path=None, session_id="none")

    # No project folder is read on the disk for the list.
    def _no_disk(*_a, **_k):
        raise AssertionError("the project list must not read project folders")

    monkeypatch.setattr("jacked.guardrails.check_project_setup", _no_disk)

    response = _client(db).get("/api/claude-settings/projects")

    assert response.status_code == 200
    assert response.json() == {"projects": sorted(paths + ["C:/work/win"])}
    assert len(response.json()["projects"]) == 26


def test_no_database_gives_an_empty_list():
    response = _client(None).get("/api/claude-settings/projects")
    assert response.status_code == 200
    assert response.json() == {"projects": []}


def test_a_database_that_fails_gives_an_empty_list_and_logs(caplog):
    class _Broken:
        def _reader(self):
            raise RuntimeError("database is locked")

    response = _client(_Broken()).get("/api/claude-settings/projects")
    assert response.status_code == 200
    assert response.json() == {"projects": []}
    assert "recorded projects" in caplog.text


def test_an_answer_that_cannot_be_encoded_is_an_error_not_an_empty_list(monkeypatch, caplog):
    """Only a failed read gives the empty list; a failed encode is a server error."""
    from jacked.api.error_handlers import value_error_handler
    from jacked.api.main import general_exception_handler

    # NaN is not JSON: the encoder refuses it with a ValueError.
    monkeypatch.setattr(
        "jacked.web.project_activity.list_recorded_projects", lambda db: [float("nan")]
    )

    bare = TestClient(_client(object()).app, raise_server_exceptions=False)
    with caplog.at_level("ERROR"):
        response = bare.get("/api/claude-settings/projects")
    assert response.status_code == 500
    assert "Could not read the recorded projects" not in caplog.text

    # With the service's handlers, the status is the one FastAPI's default
    # path gives for the same answer (a ValueError from the encoder).
    def build(route):
        app = FastAPI()
        app.add_exception_handler(ValueError, value_error_handler)
        app.add_exception_handler(Exception, general_exception_handler)
        app.state.db = object()
        app.include_router(route, prefix="/api")
        return TestClient(app, raise_server_exceptions=False)

    from fastapi import APIRouter

    default = APIRouter()
    default.add_api_route("/claude-settings/projects", lambda: {"projects": [float("nan")]})
    served = build(permissions.router).get("/api/claude-settings/projects")
    expected = build(default).get("/api/claude-settings/projects")
    assert served.status_code == expected.status_code != 200
    assert served.content == expected.content
