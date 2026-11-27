"""Large JSON answers of the dashboard API are encoded off the event loop.

FastAPI encodes the return value of a route on the event loop, for a plain
``def`` route and for an ``async def`` route. The stall watchdog logged a
5.1 s stall in the JSON encoding of one large answer. Each route that sends
a list of stored rows now encodes its own answer with
``jacked.api.threaded_json``, in the worker thread that runs the route (a
plain ``def`` route) or through ``asyncio.to_thread`` (an ``async def``
route).

These tests prove four things:

- Each changed route sends the bytes, the status and the headers that
  FastAPI's default path sends for the same content and the same
  ``response_model`` (a twin route on a fresh app).
- A route with a ``response_model`` still validates and filters its answer.
- No JSON encoding of a listed route runs on the event loop thread. The
  check reads the framework calls (``serialize_response``,
  ``JSONResponse.render``, ``TypeAdapter.dump_json``) and the item encoder
  of ``threaded_json``.
- ``json_response`` encodes a list one item at a time, with the bytes of
  ``JSONResponse.render``.
- The answer holds every row: the change adds no limit and no page size.

The apps are built in-process on temporary databases. No test starts a
server or opens the real dashboard.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fastapi.routing
import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import ResponseValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel, TypeAdapter, ValidationError
from starlette.responses import JSONResponse

import jacked
from jacked.api import log_capture
from jacked.api.error_handlers import value_error_handler
from jacked.api.routes import analytics, logs, permissions, settings_swap, system
from jacked.api.routes import auth as routes_auth
from jacked.web.analytics_db import AnalyticsDB
from jacked.web.database import Database

SESSION = "11111111-2222-3333-4444-555555555555"
# Non-ASCII text: ensure_ascii=False sends it as UTF-8 bytes, not as \u escapes.
TEXT = "café ✓ 日本"
# json.dumps writes 1e-07 and pydantic writes 1e-7, so a route that goes
# through the wrong encoder sends different bytes.
TINY = 1e-07

# Every route that this change sends through threaded_json: (URL, route path).
CHANGED_ROUTES = [
    ("/api/analytics/agents?days=7", "/api/analytics/agents"),
    ("/api/analytics/hooks?days=7", "/api/analytics/hooks"),
    ("/api/analytics/lessons?days=7", "/api/analytics/lessons"),
    ("/api/analytics/usage-overview?days=1", "/api/analytics/usage-overview"),
    ("/api/analytics/usage-sessions?days=1", "/api/analytics/usage-sessions"),
    (f"/api/analytics/usage-session-detail/{SESSION}",
     "/api/analytics/usage-session-detail/{session_id}"),
    ("/api/analytics/usage-trends?days=7", "/api/analytics/usage-trends"),
    ("/api/analytics/usage-flags", "/api/analytics/usage-flags"),
    ("/api/logs/server", "/api/logs/server"),
    ("/api/logs/server?level=WARNING", "/api/logs/server"),
    ("/api/auth/accounts", "/api/auth/accounts"),
    ("/api/auth/accounts?include_inactive=true", "/api/auth/accounts"),
    (f"/api/auth/session-account?session_id={SESSION}", "/api/auth/session-account"),
    (f"/api/auth/session-account?session_id={SESSION[-8:]}", "/api/auth/session-account"),
    ("/api/auth/accounts/{account}/sessions", "/api/auth/accounts/{account_id}/sessions"),
    ("/api/auth/display-name-audit", "/api/auth/display-name-audit"),
    ("/api/settings/swap-log", "/api/settings/swap-log"),
    ("/api/settings/decision-log", "/api/settings/decision-log"),
    ("/api/logs/hooks", "/api/logs/hooks"),
    ("/api/logs/version-checks", "/api/logs/version-checks"),
    ("/api/installations", "/api/installations"),
    ("/api/installations/overview", "/api/installations/overview"),
    ("/api/settings", "/api/settings"),
    ("/api/claude-settings/projects", "/api/claude-settings/projects"),
]

# Routes that were checked and left: a plain ``def`` route that builds its own
# JSONResponse renders it in the worker thread already.
ALREADY_OFF_LOOP = [
    ("/api/auth/session-states", "/api/auth/session-states"),
    ("/api/auth/active-sessions", "/api/auth/active-sessions"),
]


def _ago(minutes: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _seed_main(db: Database) -> int:
    """Put rows with tricky values in each table that a changed route reads."""
    expires = int(time.time()) + 3600
    first = db.create_account("one@example.com", "tok-1", expires)
    second = db.create_account("two@example.com", "tok-2", expires)
    db.set_account_label(first["id"], TEXT)
    for i in range(3):
        db.record_agent_invocation(
            TEXT, timestamp=_ago(5 + i), session_id=SESSION, duration_ms=12.5 + i,
        )
        db.record_hook_execution(
            "PreToolUse", timestamp=_ago(5 + i), hook_name=TEXT, session_id=SESSION,
            success=i != 1, duration_ms=TINY, repo_path=f"/work/{TEXT}-{i}",
        )
    db.record_lesson(TEXT, tags=json.dumps([TEXT, "b"]))
    db.record_version_check("1.0.0", TEXT, outdated=True, cache_hit=False)
    db.record_session_account(
        SESSION, account_id=first["id"], email="one@example.com",
        detection_method="hook", repo_path=f"/work/{TEXT}-0",
    )
    db.record_swap(first["id"], second["id"], TEXT, "auto", from_5h=TINY, to_5h=None)
    db.record_decision(first["id"], "stay", reason=TEXT, detail={"score": TINY, "t": TEXT})
    db.create_installation(f"/work/{TEXT}-0", TEXT, hooks_installed=json.dumps([TEXT]))
    db.set_setting("threaded_json.probe", json.dumps({"v": TINY, "t": TEXT}))
    return first["id"]


def _seed_analytics(adb: AnalyticsDB, sessions: int = 2, per_session: int = 3) -> None:
    messages = [
        {
            "id": f"m-{s}-{i}",
            "session_id": SESSION if s == 0 else f"session-{s}",
            "project_hash": TEXT,
            "timestamp": _ago(5 + i),
            "model": TEXT,
            "input_tokens": 10,
            "output_tokens": 2,
            "estimated_cost_usd": TINY,
        }
        for s in range(sessions)
        for i in range(per_session)
    ]
    adb.insert_messages(messages)
    adb.insert_flag("cost_outlier", "warning", SESSION, TEXT, TEXT, detail=TEXT)
    adb.rollup_daily_summaries(datetime.now(timezone.utc).strftime("%Y-%m-%d"))


def _seed_log_buffer(monkeypatch) -> None:
    buffer = log_capture.ServerLogBuffer(maxlen=50)
    for level in (logging.INFO, logging.WARNING, logging.ERROR):
        buffer.handler.emit(
            logging.LogRecord("jacked.test", level, __file__, 1, TEXT, (), None)
        )
    monkeypatch.setattr(logs, "server_log_buffer", buffer)


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    """The dashboard routers on one app, with seeded temporary databases."""
    db = Database(str(tmp_path / "jacked.db"))
    adb = AnalyticsDB(db_path=str(tmp_path / "analytics.db"))
    account_id = _seed_main(db)
    _seed_analytics(adb)
    _seed_log_buffer(monkeypatch)
    # No active account: GET /accounts must not read the Keychain.
    monkeypatch.setattr(routes_auth, "_get_active_account_id_cached", lambda: None)

    app = FastAPI()
    app.state.db = db
    app.state.analytics_db = adb
    app.include_router(settings_swap.router, prefix="/api/settings")
    app.include_router(system.router, prefix="/api")
    app.include_router(analytics.router, prefix="/api/analytics")
    app.include_router(logs.router, prefix="/api")
    app.include_router(permissions.router, prefix="/api")
    app.include_router(routes_auth.router, prefix="/api/auth")
    app.state.account_id = account_id
    yield app
    db.close()
    adb.close()


def _route(app: FastAPI, path: str):
    matches = [r for r in app.routes if getattr(r, "path", None) == path and "GET" in r.methods]
    assert len(matches) == 1, f"no single GET route for {path}: {matches}"
    return matches[0]


def _url(app: FastAPI, url: str) -> str:
    return url.replace("{account}", str(app.state.account_id))


def _returns(content):
    """An endpoint with no parameters that returns ``content`` as it is."""

    def twin_endpoint():
        return content

    return twin_endpoint


def _comparable_headers(response) -> dict:
    return {k: v for k, v in response.headers.items() if k.lower() != "date"}


def test_each_listed_route_gives_the_same_bytes_as_a_default_twin_route(
    dashboard, monkeypatch
):
    from jacked.api import threaded_json

    calls: list[tuple[str, object, object]] = []
    real_json, real_model = threaded_json.json_response, threaded_json.model_response

    def spy_json(content):
        calls.append(("json", None, content))
        return real_json(content)

    def spy_model(model, content, request):
        calls.append(("model", model, content))
        return real_model(model, content, request)

    monkeypatch.setattr(threaded_json, "json_response", spy_json)
    monkeypatch.setattr(threaded_json, "model_response", spy_model)

    with TestClient(dashboard) as client:
        for url, path in CHANGED_ROUTES:
            calls.clear()
            real = client.get(_url(dashboard, url))
            assert real.status_code == 200, (url, real.status_code, real.text)
            assert len(calls) == 1, f"{url} did not encode through threaded_json: {calls}"
            kind, model, content = calls[0]
            route = _route(dashboard, path)
            # The helper gets the model of the route decorator, or no model
            # when the route has none (a return annotation counts as a model).
            if kind == "json":
                assert route.response_model is None, (url, route.response_model)
            else:
                assert model == route.response_model, (url, model, route.response_model)

            twin = FastAPI()
            twin.add_api_route(
                "/twin", _returns(content), response_model=route.response_model,
                methods=["GET"],
            )
            with TestClient(twin) as twin_client:
                default = twin_client.get("/twin")
            assert real.content == default.content, url
            assert real.status_code == default.status_code, url
            assert _comparable_headers(real) == _comparable_headers(default), url
            # Not vacuous: each answer holds a seeded row.
            assert TEXT.encode("utf-8") in real.content, f"{url} holds no seeded row"


class _Small(BaseModel):
    count: int
    names: list[str] = []


class _Wider(_Small):
    secret: str = "hidden"


def _helper_and_default(model, content):
    """GET one answer through threaded_json and through FastAPI's default path."""
    from jacked.api import threaded_json

    app = FastAPI()
    app.add_exception_handler(ValueError, value_error_handler)

    @app.get("/helper", response_model=model)
    def helper(request: Request):
        return threaded_json.model_response(model, content, request)

    @app.get("/default", response_model=model)
    def default():
        return content

    with TestClient(app, raise_server_exceptions=False) as client:
        return client.get("/helper"), client.get("/default")


def test_a_model_route_still_filters_and_validates():
    from jacked.api import threaded_json

    # Filter: a subclass instance and a dict with an extra key lose the field
    # that the model does not declare.
    for content in (_Wider(count=1, names=[TEXT]), {"count": 2, "secret": "x"}):
        helper, default = _helper_and_default(_Small, content)
        assert helper.status_code == default.status_code == 200
        assert helper.content == default.content
        assert b"secret" not in helper.content
    helper, default = _helper_and_default(list[_Small], [_Wider(count=3), {"count": 4}])
    assert helper.content == default.content == b'[{"count":3,"names":[]},{"count":4,"names":[]}]'

    # Validate: lax coercion applies the same way.
    helper, default = _helper_and_default(_Small, {"count": "5"})
    assert helper.content == default.content == b'{"count":5,"names":[]}'

    # An answer that does not fit the model is a server error (500), never
    # unchecked bytes. A pydantic ValidationError is a ValueError, and the
    # app's ValueError handler answers 400, so the helper must not let one out.
    helper, default = _helper_and_default(_Small, {"count": "many"})
    assert helper.status_code == default.status_code == 500
    assert b"many" not in helper.content

    request = Request({"type": "http", "method": "GET", "path": "/x", "headers": []})
    with pytest.raises(ResponseValidationError) as raised:
        threaded_json.model_response(_Small, {"count": "many"}, request)
    with pytest.raises(ValidationError) as plain:
        TypeAdapter(_Small).validate_python({"count": "many"}, from_attributes=True)
    expected = [
        {**err, "loc": ("response", *err["loc"])}
        for err in plain.value.errors(include_url=False)
    ]
    assert list(raised.value.errors()) == expected


def test_a_model_route_error_names_its_route_in_the_log_as_fastapi_does(caplog):
    """The service log names the file, line, function and route of a bad answer."""
    from jacked.api import threaded_json
    from jacked.api.main import general_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, general_exception_handler)
    router = APIRouter()

    # One endpoint for both paths, so FastAPI's text and the helper's text
    # can be equal only when the helper names the same route.
    @router.get("/probe/{path}", response_model=_Small)
    def probe(path: str, request: Request):
        bad = {"count": "many"}
        if path == "helper":
            return threaded_json.model_response(_Small, bad, request)
        return bad

    app.include_router(router, prefix="/api")
    texts = {}
    with TestClient(app, raise_server_exceptions=False) as client:
        for path in ("default", "helper"):
            caplog.clear()
            with caplog.at_level(logging.ERROR, logger="jacked.api.main"):
                assert client.get(f"/api/probe/{path}").status_code == 500
            texts[path] = [
                r.getMessage() for r in caplog.records if r.getMessage().startswith("Unhandled")
            ]
    assert len(texts["helper"]) == 1
    assert texts["helper"] == texts["default"]
    line = inspect.getsourcelines(probe)[1]
    assert f'File "{inspect.getsourcefile(probe)}", line {line}, in probe' in texts["helper"][0]
    assert "GET /api/probe/{path}" in texts["helper"][0]


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.mark.parametrize("url,path", CHANGED_ROUTES + ALREADY_OFF_LOOP)
def test_the_encoding_runs_off_the_event_loop_thread(dashboard, monkeypatch, url, path):
    from jacked.api import threaded_json

    seen: list[tuple[str, bool]] = []
    real_serialize = fastapi.routing.serialize_response
    real_render = JSONResponse.render
    real_dump = TypeAdapter.dump_json
    real_encode = threaded_json._ENCODE

    async def spy_serialize(*args, **kwargs):
        seen.append(("serialize_response", _on_loop()))
        return await real_serialize(*args, **kwargs)

    def spy_render(self, content):
        seen.append(("JSONResponse.render", _on_loop()))
        return real_render(self, content)

    def spy_dump(self, *args, **kwargs):
        seen.append(("TypeAdapter.dump_json", _on_loop()))
        return real_dump(self, *args, **kwargs)

    def spy_encode(value):
        seen.append(("threaded_json._ENCODE", _on_loop()))
        return real_encode(value)

    monkeypatch.setattr(fastapi.routing, "serialize_response", spy_serialize)
    monkeypatch.setattr(threaded_json, "_ENCODE", spy_encode)
    monkeypatch.setattr(JSONResponse, "render", spy_render)
    monkeypatch.setattr(TypeAdapter, "dump_json", spy_dump)

    with TestClient(dashboard) as client:
        _route(dashboard, path)
        response = client.get(_url(dashboard, url))
    assert response.status_code == 200, (url, response.text)
    assert seen, f"{url}: no JSON encoding was seen"
    on_loop = [name for name, loop in seen if loop or name == "serialize_response"]
    assert on_loop == [], f"{url}: encoded on the event loop by {on_loop}"


@pytest.mark.parametrize("content", [
    # A list that is a value of a dict at the top: the {"messages": [...]} shape.
    {"messages": [{"text": TEXT, "nested": {"a": [1, {"b": None}], "c": TINY}}, [], {}],
     "empty": [], "count": 3, "label": TEXT},
    # A list at the top.
    [{"text": TEXT, "nested": {"d": {"e": []}}}, [], TINY, None, True, "\u2028"],
    [],
    {},
    # A key that is not a string goes to json.dumps whole, which writes it as text.
    {1: [TEXT], "x": []},
    TEXT,
])
def test_a_chunked_answer_has_the_bytes_of_json_response_render(content):
    from jacked.api import threaded_json

    expected = JSONResponse(jsonable_encoder(content))
    actual = threaded_json.json_response(content)
    assert actual.body == expected.body
    assert actual.status_code == expected.status_code
    assert actual.headers.items() == expected.headers.items()


def test_json_response_encodes_each_list_item_in_its_own_call(monkeypatch):
    """No single C encoder call covers a whole list, so the loop can run between items."""
    from jacked.api import threaded_json

    sizes: list[int] = []
    real_encode = threaded_json._ENCODE

    def spy_encode(value):
        text = real_encode(value)
        sizes.append(len(text))
        return text

    monkeypatch.setattr(threaded_json, "_ENCODE", spy_encode)
    rows = [{"id": i, "text": TEXT} for i in range(1_000)]
    for content in ({"messages": rows, "total": 1_000}, rows):
        sizes.clear()
        body = threaded_json.json_response(content).body
        assert body == JSONResponse(content).body
        # One call for each row, plus the keys and the scalar of the dict shape.
        assert len(sizes) >= len(rows)
        assert max(sizes) < len(body) / 100


def test_a_chunked_answer_still_refuses_a_value_that_is_not_json():
    """The encoder refuses what JSONResponse refuses, as a server fault."""
    from jacked.api import threaded_json

    for content in ({"rows": [1.0, float("nan")]}, [float("inf")]):
        with pytest.raises(ValueError):
            JSONResponse(content)
        with pytest.raises(threaded_json.ResponseEncodingError) as raised:
            threaded_json.json_response(content)
        assert not isinstance(raised.value, ValueError)
        assert isinstance(raised.value.__cause__, ValueError)


class _Opaque:
    """A value with no JSON form whose text must never reach a log."""

    def __repr__(self):
        return PAYLOAD_MARKER

    __str__ = __repr__


PAYLOAD_MARKER = "payload-marker-7f3a"


@pytest.fixture
def real_app(monkeypatch):
    """The service app with all of its handlers and middleware, no lifespan.

    A plain TestClient (no ``with``) never runs the lifespan, so no
    background loop starts and the real home folder is not touched.
    """
    from jacked.api.main import app

    sentinel = object()
    previous = getattr(app.state, "db", sentinel)
    app.state.db = object()
    try:
        yield app
    finally:
        if previous is sentinel:
            app.state._state.pop("db", None)
        else:
            app.state.db = previous


def _main_log_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "jacked.api.main"]


def test_an_answer_with_nan_is_a_500_in_the_real_app(real_app, monkeypatch, caplog):
    """Not 400 VALIDATION_ERROR: the general handler answers and logs one line."""
    monkeypatch.setattr(
        "jacked.web.project_activity.list_recorded_projects",
        lambda db: [PAYLOAD_MARKER, float("nan")],
    )
    client = TestClient(real_app, raise_server_exceptions=False)
    with caplog.at_level(logging.WARNING):
        response = client.get("/api/claude-settings/projects")

    assert response.status_code == 500
    assert response.json() == {
        "error": {"message": "An internal error occurred", "code": "INTERNAL_ERROR"}
    }
    assert _main_log_lines(caplog) == [
        "Unhandled exception: The answer could not be encoded as JSON."
    ]
    assert PAYLOAD_MARKER not in caplog.text
    assert PAYLOAD_MARKER not in response.text


def test_a_model_answer_with_no_json_form_is_a_500_that_names_the_route(
    real_app, monkeypatch, caplog
):
    from jacked.api.routes import logs

    class _Buffer:
        buffer_size = 1

        def get_recent(self, limit=200):
            return [{"level": "INFO", "msg": _Opaque()}]

    monkeypatch.setattr(logs, "server_log_buffer", _Buffer())
    client = TestClient(real_app, raise_server_exceptions=False)
    with caplog.at_level(logging.WARNING):
        response = client.get("/api/logs/server")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert _main_log_lines(caplog) == [
        "Unhandled exception: The answer of GET /api/logs/server could not be encoded as JSON."
    ]
    assert PAYLOAD_MARKER not in caplog.text


def test_a_listed_route_answer_holds_every_row(tmp_path):
    adb = AnalyticsDB(db_path=str(tmp_path / "analytics.db"))
    # More rows than any limit in the code (10,000) and more sessions than
    # any page.
    adb.insert_messages([
        {
            "id": f"big-{i}", "session_id": SESSION, "project_hash": TEXT,
            "timestamp": _ago(1 + i % 600), "model": TEXT, "estimated_cost_usd": TINY,
        }
        for i in range(12_345)
    ])
    adb.insert_messages([
        {
            "id": f"many-{s}", "session_id": f"session-{s}", "project_hash": TEXT,
            "timestamp": _ago(1 + s % 600), "model": TEXT, "estimated_cost_usd": TINY,
        }
        for s in range(2_500)
    ])
    app = FastAPI()
    app.state.analytics_db = adb
    app.include_router(analytics.router, prefix="/api/analytics")
    try:
        with TestClient(app) as client:
            detail = client.get(f"/api/analytics/usage-session-detail/{SESSION}").json()
            sessions = client.get("/api/analytics/usage-sessions?days=1").json()
    finally:
        adb.close()
    assert len(detail["messages"]) == 12_345
    assert {m["id"] for m in detail["messages"]} == {f"big-{i}" for i in range(12_345)}
    assert len(sessions["sessions"]) == 2_501


ENCODERS = {"json_response", "model_response"}


def _encoder_calls_on_the_loop(tree: ast.Module) -> list[int]:
    """Lines where an ``async def`` itself calls a threaded_json encoder.

    A call inside a lambda or a nested ``def`` is the body of a worker
    thread (``asyncio.to_thread(lambda: ...)``), so it is not counted.
    """
    hits = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        stack = list(ast.iter_child_nodes(fn))
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                if name in ENCODERS:
                    hits.append(node.lineno)
            stack.extend(ast.iter_child_nodes(node))
    return hits


def test_no_coroutine_calls_an_encoder_on_the_loop():
    package = Path(jacked.__file__).resolve().parent
    offenders = [
        f"{path.relative_to(package.parent)}:{line}"
        for path in sorted(package.rglob("*.py"))
        for line in _encoder_calls_on_the_loop(ast.parse(path.read_text(encoding="utf-8")))
    ]
    assert offenders == [], (
        "An async def calls a threaded_json encoder on the event loop. "
        f"Use asyncio.to_thread: {offenders}"
    )
    # The scan sees a direct call and skips a call inside a worker lambda.
    sample = (
        "async def bad():\n    return threaded_json.json_response({})\n"
        "async def good():\n    return await asyncio.to_thread(lambda: model_response(int, 1))\n"
    )
    assert _encoder_calls_on_the_loop(ast.parse(sample)) == [2]
