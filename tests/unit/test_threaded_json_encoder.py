"""The threaded_json encoder sends the bytes of JSONResponse and refuses what it refuses.

``jacked.api.threaded_json.json_response`` encodes a list one item at a time,
so the event loop can run between items, and gives the bytes of
``JSONResponse.render``. A value with no JSON form is a server fault: the
real app answers 500, names the route in its log, and logs no part of the
value. No ``async def`` in jacked calls an encoder on the event loop. The
route tests are in test_threaded_json.py.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

import jacked
from tests.unit.test_threaded_json import TEXT, TINY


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
