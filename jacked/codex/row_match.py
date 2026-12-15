"""Which stored Codex account a Codex login belongs to.

One rule for every place that maps a login to an account row: the Add and
re-auth sign-ins, the live-owner check, the swap's capture of the outgoing
login, the timer copy into the active slot, the usage poll and the /dcr
engine check. A stored row is keyed on (email, organization_uuid), the same
key ``Database.create_account`` enforces, and a Codex login carries both: the
email of the id token and ``chatgpt_account_id`` as the organization.

Two logins that share a workspace (two seats of one ChatGPT Team) carry the
same ``chatgpt_account_id``, and one person can sign in to a personal account
and a Team workspace under the same email. Neither is the same account, so a
match on the organization alone, or on the email alone, would write one
account's single-use tokens over another's.

Stdlib only: the /dcr engine check imports it on its hot path.
"""

from __future__ import annotations

from typing import Callable, Iterable, Optional, TypeVar

EXACT = 2
LEGACY = 1
NONE = 0

Row = TypeVar("Row")


def _norm(value: Optional[str]) -> str:
    return (value or "").strip()


def codex_row_match(row_email, row_org, email, org) -> int:
    """How well a stored row matches a login: EXACT, LEGACY or NONE.

    EXACT: the same email (any case) and the same organization, "" included.
    LEGACY: a match that predates organizations on one side: the same email
    with one organization missing, or an API-key login (no email) whose
    organization equals the row's.

    >>> codex_row_match("a@x.com", "W", "A@X.com", "W")
    2
    >>> codex_row_match("a@x.com", "", "a@x.com", "")
    2
    >>> codex_row_match("a@x.com", "", "a@x.com", "W")     # legacy row, no organization
    1
    >>> codex_row_match("a@x.com", "W", None, "W")          # API-key login, no email
    1
    >>> codex_row_match("a@x.com", "W", "b@x.com", "W")     # another seat of the workspace
    0
    >>> codex_row_match("a@x.com", "W", "a@x.com", "T")     # the same person, another workspace
    0
    >>> codex_row_match("a@x.com", "W", None, "")
    0
    """
    row_email, email = _norm(row_email).lower(), _norm(email).lower()
    row_org, org = _norm(row_org), _norm(org)
    if email and row_email:
        if email != row_email:
            return NONE
        if row_org == org:
            return EXACT
        return LEGACY if not (row_org and org) else NONE
    return LEGACY if org and row_org == org else NONE


def pick_codex_row(
    rows: Iterable[Row],
    email: Optional[str],
    org: Optional[str],
    key: Callable[[Row], tuple],
) -> Optional[Row]:
    """The row a login belongs to: the EXACT match, else the one LEGACY match.

    *key* returns a row's ``(email, organization_uuid)``. Two legacy matches
    are no match: a login with no email and two seats of its workspace stored,
    or a login with no workspace and two workspaces of its email, could be
    either account, and a token write to the wrong one is a credential leak.
    Every caller refuses on None (the swap does not capture, the Add makes a
    new card).

    >>> rows = [("a@x.com", "W"), ("b@x.com", "W"), ("a@x.com", "")]
    >>> pick_codex_row(rows, "b@x.com", "W", key=lambda r: r)
    ('b@x.com', 'W')
    >>> pick_codex_row(rows, "a@x.com", "T", key=lambda r: r)
    ('a@x.com', '')
    >>> pick_codex_row(rows, "c@x.com", "W", key=lambda r: r) is None
    True
    >>> pick_codex_row(rows, None, "W", key=lambda r: r) is None     # either seat
    True
    >>> pick_codex_row([("a@x.com", "W")], None, "W", key=lambda r: r)
    ('a@x.com', 'W')
    """
    legacy: list[Row] = []
    for row in rows:
        rank = codex_row_match(*key(row), email, org)
        if rank == EXACT:
            return row
        if rank == LEGACY:
            legacy.append(row)
    return legacy[0] if len(legacy) == 1 else None
