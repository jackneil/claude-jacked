"""Digests that tell the dashboard watchers when a value on the page changed.

The accounts watcher (``jacked.api.watchers.accounts_watch_loop``) reads the
accounts table and the swap log after each write to the database. It sends
``accounts_changed`` or ``swap_log_changed`` only when the digest of that
read is different from the digest of the previous read. PRAGMA data_version
moves on a write to any table, so data_version alone is not a change.

``accounts_digest`` hashes the rows that ``GET /api/auth/accounts`` converts
(``Database.list_accounts(include_inactive=True)``). It changes these values
before the hash:

* The four token columns (``access_token``, ``refresh_token``,
  ``cc_access_token`` and ``cc_refresh_token``) go into the hash only as
  "present" or "absent". The page sees only that a token exists
  (``has_cc_token``, ``has_refresh_token``, ``cc_needs_auth``), and no secret
  goes into a hash. A token rotation also writes a new expiry time, and the
  expiry time stays in the hash.
* ``ACCOUNT_STAMP_COLUMNS`` are removed. Each one is a time stamp that a
  routine write sets again when no value that the page shows changed. No
  page code reads any of them:

  * ``updated_at``: the time of the last write to the row.
  * ``last_used_at``: the time that jacked last used the account.
  * ``last_error_at``: the time of the last error. ``last_error`` (the text)
    stays in the hash.
  * ``last_validated_at``: the time of the last validation. The page reads it
    only once, when the view opens, to select the accounts to validate.
    ``validation_status`` stays in the hash.
  * ``cached_5h_read_at`` and ``cached_7d_read_at``: the read stamp of each
    usage window. The response does not carry them.
  * ``profile_fetched_at``: the time of the last profile fetch.
    ``profile_json`` stays in the hash.

Every other column stays in the hash. ``usage_cached_at`` stays: the page
reads it for the cache age and for the state of each usage bar
(``components/usage.js``). Most usage writers (the all-accounts refresh, the
full sweep, the keeper confirmation, the Codex reader and the CLI) send no
WebSocket message, so this digest is the only push for their writes.

``rows_digest`` takes the rows of ``SWAP_LOG_DIGEST_SQL``: the count and
the highest id of each status. A new row changes the count. A status change
(``pending`` to ``committed`` or ``failed``) moves a row from one status to
another. The query reads every row of the table and keeps no row: it has no
limit.

``SWAP_DECISION_DIGEST_SQL`` gives the highest id of each decision row that
a credential switch writes (``credential_switch_committed`` and
``credential_switch_outcome``, from ``jacked.web.credential_repository``).
These writers can run in the CLI and send no ``decision_log_entry``. The
auto-swap tick sends ``decision_log_entry`` itself for its own rows, so the
query leaves those rows out and the page does not get each tick twice. The
rows are never updated, so a new row is the only change. The query uses the
index on ``decision_log.action``.

``credential_identity_key`` takes a resolver ``SnapshotUpdate`` and gives the
values that ``/api/auth/active-credential`` and the selected account depend
on: the state, the observed account and the selected account. It keeps out
the evidence, because the evidence of the identity watcher changes from one
pass to the next with no change of identity.

>>> rows = [{"id": 1, "email": "a@example.test", "access_token": "secret",
...          "refresh_token": None, "updated_at": "2026-11-26 10:00:00"}]
>>> before = accounts_digest(rows)
>>> accounts_digest([dict(rows[0], updated_at="2026-11-26 10:05:00")]) == before
True
>>> accounts_digest([dict(rows[0], access_token="rotated")]) == before
True
>>> accounts_digest([dict(rows[0], refresh_token="new")]) == before
False
>>> accounts_digest([dict(rows[0], email="b@example.test")]) == before
False
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

ACCOUNT_STAMP_COLUMNS = frozenset(
    {
        "updated_at",
        "last_used_at",
        "last_error_at",
        "last_validated_at",
        "cached_5h_read_at",
        "cached_7d_read_at",
        "profile_fetched_at",
    }
)

ACCOUNT_SECRET_COLUMNS = frozenset(
    {"access_token", "refresh_token", "cc_access_token", "cc_refresh_token"}
)

SWAP_LOG_DIGEST_SQL = (
    "SELECT status, COUNT(*), MAX(id) FROM swap_log GROUP BY status ORDER BY status"
)

SWAP_DECISION_DIGEST_SQL = (
    "SELECT action, MAX(id) FROM decision_log"
    " WHERE action IN ('credential_switch_committed', 'credential_switch_outcome')"
    " GROUP BY action ORDER BY action"
)


def _account_view(row: dict) -> dict:
    """Return the row with the stamps removed and each token as a presence flag.

    >>> _account_view({"id": 1, "access_token": "x", "updated_at": "t"})
    {'id': 1, 'access_token': True}
    """
    view: dict[str, Any] = {}
    for key, value in row.items():
        if key in ACCOUNT_STAMP_COLUMNS:
            continue
        view[key] = bool(value) if key in ACCOUNT_SECRET_COLUMNS else value
    return view


def accounts_digest(rows: Iterable[dict]) -> str:
    """Return one SHA-256 hex digest of all the account rows, in their order.

    The order is part of the digest, because the page shows the accounts in
    priority order.

    >>> accounts_digest([]) == accounts_digest([])
    True
    >>> a, b = {"id": 1}, {"id": 2}
    >>> accounts_digest([a, b]) == accounts_digest([b, a])
    False
    """
    payload = json.dumps(
        [_account_view(row) for row in rows],
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def rows_digest(rows: Iterable[Iterable[Any]]) -> tuple:
    """Return the rows of a digest query as one comparable value.

    >>> rows_digest([("committed", 2, 7)])
    (('committed', 2, 7),)
    """
    return tuple(tuple(row) for row in rows)


def credential_identity_key(update: Any) -> tuple:
    """Return (state, observed account id, selected account id) of an update.

    >>> from types import SimpleNamespace as NS
    >>> update = NS(state=NS(value="resolved"), observed=NS(account_id=3),
    ...             desired=NS(account_id=3), evidence=("a",))
    >>> credential_identity_key(update)
    ('resolved', 3, 3)
    >>> credential_identity_key(NS(state=NS(value="unusable"), observed=None,
    ...                            desired=None, evidence=()))
    ('unusable', None, None)
    """
    state = getattr(update.state, "value", update.state)
    observed = getattr(update.observed, "account_id", None)
    desired = getattr(update.desired, "account_id", None)
    return (state, observed, desired)
