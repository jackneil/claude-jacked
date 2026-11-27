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
  ``tests/unit/test_threaded_json.py`` fails when a coroutine does.

The bytes are the same as the bytes of FastAPI's default path:

- ``json_response`` is for a route with no ``response_model``. It runs
  ``jsonable_encoder``, then writes the bytes of ``JSONResponse.render``
  (``ensure_ascii=False``, ``allow_nan=False``, separators ``(",", ":")``).
  It encodes a list one item at a time and joins the parts. One C
  ``json.dumps`` call holds the GIL from start to end, so one call for a
  large list stops the event loop for that full time, even from a worker
  thread. A short call for each item lets the loop run between the items.
- ``model_response`` is for a route with a ``response_model``, or with a
  return annotation, which FastAPI uses as the model. It validates the answer
  against the model and writes it with pydantic, the same as FastAPI does.
  Fields that the model does not declare are not sent. An answer that does
  not agree with the model is a server error, not unchecked bytes.

These functions do not remove rows and do not cut fields. The answer stays
complete.
"""

from __future__ import annotations

import json
from functools import cache
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import ResponseValidationError
from pydantic import TypeAdapter, ValidationError
from starlette.responses import Response


# The options of starlette's JSONResponse.render. One encoder is safe to share
# between threads: each encode() call makes its own C encoder.
_ENCODE = json.JSONEncoder(
    ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":")
).encode


def _encode_list(items: list) -> str:
    return "[" + ",".join(_ENCODE(item) for item in items) + "]"


def _encode_in_parts(value: Any) -> str:
    """Return the text of ``_ENCODE(value)``, with each large list encoded in parts.

    A list at the top, or a list that is a value of a dict at the top, is
    encoded one item at a time. A dict with a key that is not a string goes
    to ``_ENCODE`` whole, because ``json.dumps`` changes such a key to text.

    >>> value = {"rows": [{"n": "é"}, [], None], "total": 1.5}
    >>> _encode_in_parts(value) == _ENCODE(value)
    True
    >>> _encode_in_parts({1: [True]})
    '{"1":[true]}'
    """
    if isinstance(value, list):
        return _encode_list(value)
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return "{" + ",".join(
            _ENCODE(key) + ":" + (_encode_list(item) if isinstance(item, list) else _ENCODE(item))
            for key, item in value.items()
        ) + "}"
    return _ENCODE(value)


def json_response(content: Any) -> Response:
    """Encode ``content`` as FastAPI encodes a route that has no model.

    >>> json_response({"name": "café", "rows": [1, None]}).body.decode("utf-8")
    '{"name":"café","rows":[1,null]}'
    """
    body = _encode_in_parts(jsonable_encoder(content)).encode("utf-8")
    return Response(body, media_type="application/json")


@cache
def _adapter(model: Any) -> TypeAdapter:
    """Return the one ``TypeAdapter`` for ``model``.

    The cache holds one entry for each model type that a route declares.
    That is a fixed set, so the cache does not grow with the data.
    """
    return TypeAdapter(model)


def model_response(model: Any, content: Any) -> Response:
    """Validate ``content`` against ``model`` and encode it as FastAPI does.

    ``model`` is the ``response_model`` of the route: a pydantic model, or a
    type such as ``list[Model]`` or ``dict``. This function makes the same
    calls as FastAPI: ``validate_python`` with ``from_attributes=True``, then
    ``dump_json`` with ``by_alias=True``.

    A ``ResponseValidationError`` comes out when ``content`` does not agree
    with ``model``. This is the error that FastAPI gives, so the service
    answers 500. A pydantic ``ValidationError`` is a ``ValueError``, and the
    service answers 400 to an unhandled ``ValueError``, so this function does
    not let one out.

    >>> from pydantic import BaseModel
    >>> class Row(BaseModel):
    ...     count: int
    >>> model_response(list[Row], [{"count": "3", "extra": "x"}]).body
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
        raise ResponseValidationError(errors, body=content) from None
    return Response(adapter.dump_json(value, by_alias=True), media_type="application/json")
