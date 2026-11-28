"""Encode the JSON answer of a dashboard route in the thread that calls this module.

FastAPI encodes the return value of a route on the event loop. This is true
for a plain ``def`` route and for an ``async def`` route. The service has one
event loop, so the encoding of one large answer stops every route and every
background loop until it ends. The stall watchdog logged a 5.1 s stall of this
type.

A route that sends a list of stored rows gives its answer to this module and
returns the ``Response`` that it gets back. FastAPI sends a ``Response`` as
it is, so the event loop does no encoding.

- A plain ``def`` route calls the function directly. FastAPI runs that route
  in its threadpool, so the encoding runs in a worker thread.
- An ``async def`` route must use ``await asyncio.to_thread(...)``. Do not
  call a function of this module directly in a coroutine.
  ``tests/unit/test_threaded_json_encoder.py`` fails when a coroutine does.

The bytes are the same as the bytes of FastAPI's default path:

- ``json_response`` is for a route with no ``response_model``. It runs
  ``jsonable_encoder``, then writes the bytes of ``JSONResponse.render``
  (``ensure_ascii=False``, ``allow_nan=False``, separators ``(",", ":")``).
  It encodes a list one item at a time and joins the parts once. One C
  ``json.dumps`` call holds the GIL from start to end, so one call for a
  large list stops the event loop for that full time, even from a worker
  thread. A short call for each item lets the loop run between the items.
- ``model_response`` is for a route with a ``response_model``, or with a
  return annotation, which FastAPI uses as the model. It validates the answer
  against the model and writes it with pydantic, the same as FastAPI does.
  Fields that the model does not declare are not sent. An answer that does
  not agree with the model is a server error, not unchecked bytes. The error
  names the route as FastAPI's own error does.

An answer that cannot be encoded (NaN or infinity, which ``allow_nan=False``
refuses, or a value with no JSON form) is a fault of the server, not of the
request. Both functions raise ``ResponseEncodingError`` for it. That is not
a ``ValueError``, so the service's ``ValueError`` handler (400, for bad input)
does not take it, and the general handler answers 500 and logs it. Its text
holds no value of the answer.

These functions do not remove rows and do not cut fields. The answer stays
complete.
"""

from __future__ import annotations

import inspect
import json
from functools import cache
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import EndpointContext, ResponseValidationError
from pydantic import TypeAdapter, ValidationError
from starlette.requests import Request
from starlette.responses import Response


class ResponseEncodingError(RuntimeError):
    """An answer of a route that cannot be encoded as JSON (a server fault).

    The text names the route when the caller gives it, and holds no value of
    the answer. The cause (``__cause__``) is the encoder's own error.
    """


def _encoding_error(route: str | None) -> ResponseEncodingError:
    where = f" of {route}" if route else ""
    return ResponseEncodingError(f"The answer{where} could not be encoded as JSON.")


# The options of starlette's JSONResponse.render. One encoder is safe to share
# between threads: each encode() call makes its own C encoder.
_ENCODE = json.JSONEncoder(
    ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":")
).encode


def _add_list(parts: list[str], items: list) -> None:
    parts.append("[")
    for index, item in enumerate(items):
        if index:
            parts.append(",")
        parts.append(_ENCODE(item))
    parts.append("]")


def _encode_body(value: Any) -> bytes:
    """Return the bytes of ``_ENCODE(value)``, with each large list encoded in parts.

    A list at the top, or a list that is a value of a dict at the top, is
    encoded one item at a time into one flat list of parts. One ``str`` join
    and one UTF-8 encode make the body, so the body is copied two times. A
    ``bytes`` join would copy it one time, but it keeps a buffer record of
    80 bytes for each part while it runs (about 32 MB more for 200,000 rows).
    A dict with a key that is not a string goes to ``_ENCODE`` whole,
    because ``json.dumps`` changes such a key to text.

    >>> value = {"rows": [{"n": "é"}, [], None], "total": 1.5}
    >>> _encode_body(value) == _ENCODE(value).encode("utf-8")
    True
    >>> _encode_body({1: [True]})
    b'{"1":[true]}'
    """
    if isinstance(value, list):
        parts: list[str] = []
        _add_list(parts, value)
    elif isinstance(value, dict) and all(isinstance(key, str) for key in value):
        parts = ["{"]
        for index, (key, item) in enumerate(value.items()):
            if index:
                parts.append(",")
            parts.append(_ENCODE(key))
            parts.append(":")
            if isinstance(item, list):
                _add_list(parts, item)
            else:
                parts.append(_ENCODE(item))
        parts.append("}")
    else:
        return _ENCODE(value).encode("utf-8")
    text = "".join(parts)
    del parts  # The parts go before the encode makes the second copy.
    return text.encode("utf-8")


def json_response(content: Any) -> Response:
    """Encode ``content`` as FastAPI encodes a route that has no model.

    An answer with no JSON form raises ``ResponseEncodingError``.

    >>> json_response({"name": "café", "rows": [1, None]}).body.decode("utf-8")
    '{"name":"café","rows":[1,null]}'
    >>> json_response({"rows": [float("nan")]})
    Traceback (most recent call last):
    ...
    jacked.api.threaded_json.ResponseEncodingError: The answer could not be encoded as JSON.
    """
    try:
        body = _encode_body(jsonable_encoder(content))
    except (ValueError, TypeError) as exc:
        raise _encoding_error(None) from exc
    return Response(body, media_type="application/json")


@cache
def _adapter(model: Any) -> TypeAdapter:
    """Return the one ``TypeAdapter`` for ``model``.

    The cache holds one entry for each model type that a route declares.
    That is a fixed set, so the cache does not grow with the data.
    """
    return TypeAdapter(model)


def _endpoint_context(request: Request) -> EndpointContext:
    """Return the route context that FastAPI puts on its own validation error.

    FastAPI names the endpoint function (file, line, function) and the route
    (method and path) in the text of a ``ResponseValidationError``. The
    service log shows that text, so an error from this module names the
    route the same way.

    >>> scope = {"type": "http", "method": "GET", "path": "/x", "headers": []}
    >>> _endpoint_context(Request(scope))
    {}
    """
    route = request.scope.get("route")
    endpoint = getattr(route, "endpoint", None)
    ctx = EndpointContext()
    if endpoint is not None:
        try:
            if (source_file := inspect.getsourcefile(endpoint)) is not None:
                ctx["file"] = source_file
            if (line := inspect.getsourcelines(endpoint)[1]) is not None:
                ctx["line"] = line
            if (name := getattr(endpoint, "__name__", None)) is not None:
                ctx["function"] = name
        except Exception:
            ctx = EndpointContext()
    path = getattr(route, "path_format", None)
    if path:
        mount_path = request.scope.get("root_path", "").rstrip("/")
        ctx["path"] = f"{request.method} {mount_path}{path}"
    return ctx


def model_response(model: Any, content: Any, request: Request) -> Response:
    """Validate ``content`` against ``model`` and encode it as FastAPI does.

    ``model`` is the ``response_model`` of the route: a pydantic model, or a
    type such as ``list[Model]`` or ``dict``. This function makes the same
    calls as FastAPI: ``validate_python`` with ``from_attributes=True``, then
    ``dump_json`` with ``by_alias=True``. ``request`` is the request of the
    route. An error names its route from it.

    A ``ResponseEncodingError`` that names the route comes out when pydantic
    cannot write the validated value as JSON.

    A ``ResponseValidationError`` comes out when ``content`` does not agree
    with ``model``. This is the error that FastAPI gives, with the same
    errors and the same route context, so the service answers 500 and logs
    the same text. A pydantic ``ValidationError`` is a ``ValueError``, and
    the service answers 400 to an unhandled ``ValueError``, so this function
    does not let one out.

    >>> from pydantic import BaseModel
    >>> class Row(BaseModel):
    ...     count: int
    >>> request = Request({"type": "http", "method": "GET", "path": "/x", "headers": []})
    >>> model_response(list[Row], [{"count": "3", "extra": "x"}], request).body
    b'[{"count":3}]'
    """
    adapter = _adapter(model)
    try:
        value = adapter.validate_python(content, from_attributes=True)
    except ValidationError as exc:
        errors = [
            {**err, "loc": ("response", *err.get("loc", ()))}
            for err in exc.errors(include_url=False)
        ]
        raise ResponseValidationError(
            errors, body=content, endpoint_ctx=_endpoint_context(request)
        ) from None
    try:
        body = adapter.dump_json(value, by_alias=True)
    except (ValueError, TypeError) as exc:  # PydanticSerializationError is a ValueError
        raise _encoding_error(_endpoint_context(request).get("path")) from exc
    return Response(body, media_type="application/json")
