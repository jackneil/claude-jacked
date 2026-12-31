"""``jacked codex use``: the switch, then Codex's background service."""

from __future__ import annotations

import sys
from typing import Callable, Optional

from .daemon import NEEDS_RESTART, swap_and_sync
from .switch_message import switch_message

RESTART_QUESTION = (
    "Codex still runs the login it started with: its background service keeps a login until "
    "it stops. Stopping it ends Codex work that is running, and the next Codex window starts "
    "on this account. Stop it now?"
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
    line: a stop ends running Codex work, so it never happens unasked.
    ``--restart`` stops a daemon that runs, whatever jacked thinks of it:
    it is the way out when jacked reads the daemon wrong.
    ``confirm`` is the question function (tests pass one).
    """
    result, state = swap_and_sync(db, account_id, restart=bool(restart))
    if state == NEEDS_RESTART and restart is None:
        if confirm is None and sys.stdin.isatty():
            import click

            def confirm(question: str) -> bool:
                try:
                    return click.confirm(question, default=True)
                except click.Abort:
                    # Ctrl-C, or nothing to read: on Windows NUL counts as a
                    # terminal. The switch is done, so say what is left to do.
                    click.echo()
                    return False

        if confirm is not None and confirm(RESTART_QUESTION):
            # The same step as the dashboard's yes: it writes no login, and it
            # refuses when another account became the live one meanwhile.
            state = swap_and_sync(db, account_id, restart=True, restart_only=True)[1]
    return switch_message(db, account_id, result.signed_out_id, state)
