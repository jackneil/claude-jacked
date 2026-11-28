"""The JSON form of a ledger: ``parse_ledger`` reads the bytes of a ledger file or of a ledger blob.

``jacked.testdiet.ledger`` reads the ledger file with it, and
``jacked.testdiet.batch_history`` reads the ledger of a tree with it, so
the two read one ledger by one rule. This module imports no other module of
the ledger, so each of them can import it.
"""

from __future__ import annotations

import json

from jacked.testdiet.ledger_model import LedgerError
from jacked.testdiet.model import one_line


def parse_ledger(data: bytes) -> dict:
    """The ledger in ``data``, with the rules of ``load_ledger``: ``LedgerError`` for bytes that are not a ledger.

    ``jacked tests ids`` reads the ledger of the after tree of a batch with it.

    >>> parse_ledger(b'{"rows": []}')
    {'rows': []}
    """
    return parse_object(data, "the ledger")


def parse_object(data: bytes, what: str) -> dict:
    """The JSON object in ``data``: ``LedgerError`` names ``what`` for bytes that are not one JSON object.

    A key that an object holds two times, and NaN or Infinity, are not JSON
    of a run file.

    >>> parse_object(b'{"a": 1, "a": 2}', "the baseline evidence")
    Traceback (most recent call last):
    ...
    jacked.testdiet.ledger_model.LedgerError: the baseline evidence is not valid JSON (a key is in one object two times)
    """
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_no_twin_keys, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise LedgerError(f"{what} is not valid JSON ({one_line(str(exc))[:200]})") from None
    if not isinstance(value, dict):
        raise LedgerError(f"{what} is not a JSON object")
    return value


def _no_twin_keys(pairs: list[tuple[str, object]]) -> dict:
    found: dict = {}
    for key, value in pairs:
        if key in found:
            raise ValueError("a key is in one object two times")
        found[key] = value
    return found


def _no_constant(name: str):
    raise ValueError(f"{name} is not a JSON number")
