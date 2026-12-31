"""``jacked codex use``: the switch, then Codex's background service."""

from __future__ import annotations

import sys
from typing import Callable, Optional

from .daemon import NEEDS_RESTART, swap_and_sync, sync_daemon
from .switch_message import switch_message

RESTART_QUESTION = (
    "Codex still runs as the old account: its background service keeps a login until it "
    "restarts. A restart stops Codex work that is running. Restart it now?"
)


def use_from_cli(
    db,
    account_id: int,
    restart: Optional[bool],
    confirm: Optional[Callable[[str], bool]] = None,
) -> str:
    """Switch to ``account_id`` and return the line to print.

    ``restart`` is the ``--restart/--no-restart`` flag, None when neither was
    given. Then a terminal asks, and a script gets the "needs a restart"
    line: a restart stops running Codex work, so it never happens unasked.
    ``confirm`` is the question function (tests pass one).
    """
    result, state = swap_and_sync(db, account_id, restart=bool(restart))
    if state == NEEDS_RESTART and restart is None:
        if confirm is None and sys.stdin.isatty():
            import click

            def confirm(question: str) -> bool:
                return click.confirm(question, default=True)

        if confirm is not None and confirm(RESTART_QUESTION):
            row = db.get_account(account_id) or {}
            state = sync_daemon(row.get("email"), restart=True, changed=False)
    return switch_message(db, account_id, result.signed_out_id, state)
