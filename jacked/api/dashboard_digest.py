"""Digests that tell the dashboard watchers when a value on the page changed.

The accounts watcher (``jacked.api.watchers.accounts_watch_loop``) reads the
accounts table and the swap log after each write to the database. It sends
an event only when a digest of that read is different from the digest of the
previous read. PRAGMA data_version moves on a write to any table, so
data_version alone is not a change.

``accounts_snapshot`` reads the rows that ``GET /api/auth/accounts``
converts (``Database.list_accounts(include_inactive=True)``). For each
account, in priority order, it keeps the id and two hashes:

* The usage hash covers ``ACCOUNT_USAGE_COLUMNS``: the cached 5-hour and
  7-day values, their reset times, ``usage_cached_at`` and
  ``cached_usage_raw``. Each usage write sets these columns (and the read
  stamps below), and nothing else. The page patches the usage part of a card
  in place, so a change here needs no rebuild of the view.
* The other hash covers every other column, with these changes:

  * The four token columns (``access_token``, ``refresh_token``,
    ``cc_access_token`` and ``cc_refresh_token``) go into the hash only as
    "present" or "absent". The page sees only that a token exists
    (``has_cc_token``, ``has_refresh_token``, ``cc_needs_auth``), and no
    secret goes into a hash. A token rotation also writes a new expiry time,
    and the expiry time stays in the hash.
  * ``ACCOUNT_STAMP_COLUMNS`` are removed. Each one is a time stamp that a
    routine write sets again when no value that the page shows changed. The
    response does not carry it, or no page code reads it:

    * ``updated_at``: the time of the last write to the row.
    * ``last_used_at``: the time that jacked last used the account.
    * ``last_error_at``: the time of the last error. ``last_error`` (the
      text) stays in the hash.
    * ``last_validated_at``: the time of the last validation. The page reads
      it only once, when the view opens, to select the accounts to validate.
      ``validation_status`` stays in the hash.
    * ``cached_5h_read_at`` and ``cached_7d_read_at``: the read stamp of each
      usage window.
    * ``profile_fetched_at``: the time of the last profile fetch.
      ``profile_json`` stays in the hash.
    * ``refresh_last_failed_at`` and ``cc_refresh_last_failed_at``: the time
      of the last failed token exchange of each chain. The failure type
      stays in the hash.

``account_changes`` compares two snapshots. A change to the set of accounts,
to their order or to the other hash of one account is a change of the view
(``accounts_changed``). A change to the usage hash only gives the ids of the
accounts whose usage changed (``accounts_usage_changed``). Most usage writers
(the all-accounts refresh, the full sweep, the keeper confirmation, the
Codex reader and the CLI) send no WebSocket message, so this is the only
push for their writes.

``rows_digest`` takes the rows of ``SWAP_LOG_DIGEST_SQL``: the count and the
highest id of each status. A new row changes the count. A status change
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
on: the state, the observed account and its organization, and the selected
account. It keeps out the evidence, because the evidence of the identity
watcher changes from one pass to the next with no change of identity. The
key stays on the server; no event carries it.

>>> row = {"id": 1, "email": "a@example.test", "access_token": "secret",
...        "refresh_token": None, "updated_at": "2026-11-26 10:00:00",
...        "cached_usage_5h": 10.0}
>>> before = accounts_snapshot([row])
>>> account_changes(before, accounts_snapshot([dict(row, updated_at="t2")]))
(False, [])
>>> account_changes(before, accounts_snapshot([dict(row, access_token="rotated")]))
(False, [])
>>> account_changes(before, accounts_snapshot([dict(row, cached_usage_5h=11.0)]))
(False, [1])
>>> account_changes(before, accounts_snapshot([dict(row, email="b@example.test")]))
(True, [])
>>> account_changes(before, accounts_snapshot([dict(row, refresh_token="new")]))
(True, [])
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
        "refresh_last_failed_at",
        "cc_refresh_last_failed_at",
    }
)

ACCOUNT_SECRET_COLUMNS = frozenset(
    {"access_token", "refresh_token", "cc_access_token", "cc_refresh_token"}
)

ACCOUNT_USAGE_COLUMNS = frozenset(
    {
        "cached_usage_5h",
        "cached_usage_7d",
        "cached_5h_resets_at",
        "cached_7d_resets_at",
        "usage_cached_at",
        "cached_usage_raw",
    }
)

SWAP_LOG_DIGEST_SQL = (
    "SELECT status, COUNT(*), MAX(id) FROM swap_log GROUP BY status ORDER BY status"
)

SWAP_DECISION_DIGEST_SQL = (
    "SELECT action, MAX(id) FROM decision_log"
    " WHERE action IN ('credential_switch_committed', 'credential_switch_outcome')"
    " GROUP BY action ORDER BY action"
)

# (account id, hash of the other columns, hash of the usage columns)
AccountSnapshot = tuple[tuple[Any, str, str], ...]


def stable_hash(value: Any) -> str:
    """The SHA-256 of the sorted, compact JSON form of a value.

    The digests of the accounts watcher and ``session_diff`` use it, so the
    two compare rows the same way. A value with no JSON form (a datetime)
    goes in as its text.

    >>> stable_hash({"b": 1, "a": [None]}) == stable_hash({"a": [None], "b": 1})
    True
    >>> len(stable_hash([]))
    64
    """
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _split(row: dict) -> tuple[dict, dict]:
    """Return (other columns, usage columns) of a row, as the hashes see them.

    >>> _split({"id": 1, "access_token": "x", "updated_at": "t",
    ...         "cached_usage_7d": 3.0})
    ({'id': 1, 'access_token': True}, {'cached_usage_7d': 3.0})
    """
    other: dict[str, Any] = {}
    usage: dict[str, Any] = {}
    for key, value in row.items():
        if key in ACCOUNT_STAMP_COLUMNS:
            continue
        if key in ACCOUNT_USAGE_COLUMNS:
            usage[key] = value
        elif key in ACCOUNT_SECRET_COLUMNS:
            other[key] = bool(value)
        else:
            other[key] = value
    return other, usage


def accounts_snapshot(rows: Iterable[dict]) -> AccountSnapshot:
    """Return (id, other hash, usage hash) for each account row, in order.

    >>> a, b = {"id": 1}, {"id": 2}
    >>> accounts_snapshot([a, b]) == accounts_snapshot([b, a])
    False
    """
    snapshot = []
    for row in rows:
        other, usage = _split(row)
        snapshot.append((row.get("id"), stable_hash(other), stable_hash(usage)))
    return tuple(snapshot)


def account_changes(
    previous: AccountSnapshot, current: AccountSnapshot
) -> tuple[bool, list]:
    """Return (the view changed, the ids of the accounts whose usage changed).

    When the view changed, the id list is empty: the rebuild of the view
    shows the new usage too.

    >>> one = accounts_snapshot([{"id": 1}])
    >>> account_changes(one, accounts_snapshot([{"id": 1}, {"id": 2}]))
    (True, [])
    >>> account_changes(one, one)
    (False, [])
    """
    if [(i, other) for i, other, _ in previous] != [(i, other) for i, other, _ in current]:
        return True, []
    usage_before = {i: usage for i, _, usage in previous}
    return False, [i for i, _, usage in current if usage_before.get(i) != usage]


def rows_digest(rows: Iterable[Iterable[Any]]) -> tuple:
    """Return the rows of a digest query as one comparable value.

    >>> rows_digest([("committed", 2, 7)])
    (('committed', 2, 7),)
    """
    return tuple(tuple(row) for row in rows)


def credential_identity_key(update: Any) -> tuple:
    """Return (state, observed id, observed organization, selected id).

    >>> from types import SimpleNamespace as NS
    >>> update = NS(state=NS(value="resolved"),
    ...             observed=NS(account_id=3, organization_id="org-1"),
    ...             desired=NS(account_id=3), evidence=("a",))
    >>> credential_identity_key(update)
    ('resolved', 3, 'org-1', 3)
    >>> credential_identity_key(NS(state=NS(value="unusable"), observed=None,
    ...                            desired=None, evidence=()))
    ('unusable', None, None, None)
    """
    state = getattr(update.state, "value", update.state)
    observed = getattr(update.observed, "account_id", None)
    organization = getattr(update.observed, "organization_id", None)
    desired = getattr(update.desired, "account_id", None)
    return (state, observed, organization, desired)
