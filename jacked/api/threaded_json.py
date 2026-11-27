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
  ``jsonable_encoder``, then ``JSONResponse.render`` (``ensure_ascii=False``,
  ``allow_nan=False``, separators ``(",", ":")``).
- ``model_response`` is for a route with a ``response_model``, or with a
  return annotation, which FastAPI uses as the model. It validates the answer
  against the model and writes it with pydantic, the same as FastAPI does.
  Fields that the model does not declare are not sent. An answer that does
  not agree with the model is a server error, not unchecked bytes.

These functions do not remove rows and do not cut fields. The answer stays
complete.
"""

from __future__ import annotations

from functools import cache
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import ResponseValidationError
from pydantic import TypeAdapter, ValidationError
from starlette.responses import JSONResponse, Response


def json_response(content: Any) -> JSONResponse:
    """Encode ``content`` as FastAPI encodes a route that has no model.

    >>> json_response({"name": "café", "rows": [1, None]}).body.decode("utf-8")
    '{"name":"café","rows":[1,null]}'
    """
    return JSONResponse(jsonable_encoder(content))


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
