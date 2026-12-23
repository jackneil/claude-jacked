"""The label a person typed for an account, told apart from the provider's name.

The ``display_name`` column has two writers, and no column says which one wrote
the value:

* The Claude sign-in (``jacked/web/oauth.py``, the ADD path) stores
  ``account.display_name`` of the Anthropic profile, exactly as it is, when it
  creates the row. Two accounts of one person then both read "Jack".
* ``Database.set_account_label`` stores what the user typed in "Account
  Label". It is the only code that updates the column.

The Claude row also keeps the profile (``profile_json``), so a name that is
equal to the name on the profile came from the provider. Any other name is the
user's. This is derived, not recorded: a person who renames their Anthropic
profile, and a row with no stored profile, keep the old name as a label. Both
errors show a name that could be hidden. A typed label is hidden only when it
is the same word as the profile name.
"""

from __future__ import annotations

import json
from typing import Mapping, Optional

from jacked.api.claude_identity import profile_owner_mismatch
from jacked.providers import is_claude


def _profile_name(row: Mapping) -> Optional[str]:
    """The name on the row's own stored provider profile, or None.

    Only the email decides the owner here: a re-auth that moved the row to
    another organization leaves the profile of the same person.

    >>> _profile_name({"email": "a@x.com", "profile_json":
    ...     '{"account": {"email": "A@x.com", "display_name": " Alex "}}'})
    'Alex'
    >>> _profile_name({"email": "b@x.com", "profile_json":
    ...     '{"account": {"email": "a@x.com", "display_name": "Alex"}}'}) is None
    True
    >>> [_profile_name({"email": "a@x.com", "profile_json": p}) for p in (None, "garbage", "[]", "{}")]
    [None, None, None, None]
    """
    raw = row.get("profile_json")
    if not isinstance(raw, str):
        return None
    try:
        profile = json.loads(raw)
    except ValueError:
        return None
    if profile_owner_mismatch(row.get("email"), None, None, profile, require_uuid=False):
        return None
    name = profile["account"].get("display_name")
    return name.strip() if isinstance(name, str) else None


def custom_label(row: Mapping) -> Optional[str]:
    """The label the user typed for this account, or None.

    >>> profile = '{"account": {"email": "a@x.com", "display_name": "Alex"}}'
    >>> claude = {"email": "a@x.com", "profile_json": profile}
    >>> custom_label({**claude, "display_name": "Alex"}) is None
    True
    >>> custom_label({**claude, "display_name": "Work"})
    'Work'

    The email is the title of every card, so it is not a label, in any case. A provider
    other than Claude never writes the column, so its value is the user's:

    >>> [custom_label({**claude, "display_name": n}) for n in ("a@x.com", "A@X.com", None)]
    [None, None, None]
    >>> custom_label({"provider": "codex", "email": "a@x.com", "display_name": "Alex"})
    'Alex'
    """
    name = row.get("display_name")
    name = name.strip() if isinstance(name, str) else ""
    if not name or name.casefold() == str(row.get("email") or "").strip().casefold():
        return None
    if is_claude(row) and name == _profile_name(row):
        return None
    return name
