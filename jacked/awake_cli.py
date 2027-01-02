"""The ``jacked awake`` CLI group: keep this computer awake (``jacked.service.keep_awake``).

The service process holds the request with the operating system, and a command
that exits can hold nothing. So each command here asks the running service on
this machine through the dashboard API, as the tray menu does.

``jacked.cli`` adds this group with ``main.add_command``. This module must not
import ``jacked.cli`` at load time, because ``jacked.cli`` imports it.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Callable
from typing import NoReturn, Optional

import click
from rich.console import Console
from rich.markup import escape

from jacked.service.keep_awake import MAX_MINUTES
from jacked.service_start_hint import service_start_command

logger = logging.getLogger(__name__)
console = Console()

OLD_SERVICE_TEXT = (
    "The running service is an older version of Jacked, without Keep Awake. "
    "Run `jacked service restart`, then try again."
)
# User-facing copy: no em-dash.
DEAD_SERVICE_LID_TEXT = (
    "If it stopped by force while Keep Awake was on, a closed lid may still do nothing on this laptop."
    " The service puts that back when it starts."
)
_DURATION_RE = re.compile(r"(?:([0-9]{1,5})h)?(?:([0-9]{1,5})m)?|([0-9]{1,5})")


def parse_duration(text: str) -> int:
    """The minutes of ``90m``, ``2h``, ``1h30m`` or a bare number of minutes.

    Raises ValueError for any other text, and for a time that is not from 1
    minute to ``MAX_MINUTES``.

    >>> [parse_duration(text) for text in ("90m", "2h", "1h30m", "45", " 2H ")]
    [90, 120, 90, 45, 120]
    >>> parse_duration("24h"), parse_duration("1440")
    (1440, 1440)
    >>> def refused(text):
    ...     try:
    ...         return parse_duration(text)
    ...     except ValueError:
    ...         return "refused"
    >>> [refused(text) for text in ("", "0", "0h", "1441", "24h1m", "1.5h", "-5", "30m1h", "soon")]
    ['refused', 'refused', 'refused', 'refused', 'refused', 'refused', 'refused', 'refused', 'refused']
    >>> parse_duration("2 days")
    Traceback (most recent call last):
    ValueError: '2 days' is not a time from 1 minute to 24 hours. Use 90m, 2h, 1h30m or a number of minutes.
    """
    match = _DURATION_RE.fullmatch(text.strip().lower())
    hours, minutes, bare = (int(part or 0) for part in match.groups()) if match else (0, 0, 0)
    total = hours * 60 + minutes + bare
    if not 1 <= total <= MAX_MINUTES:
        raise ValueError(
            f"{text!r} is not a time from 1 minute to {MAX_MINUTES // 60} hours. "
            "Use 90m, 2h, 1h30m or a number of minutes."
        )
    return total


def state_line(state: dict) -> str:
    """One line that says what Keep Awake does now.

    >>> state_line({"active": False}), state_line({"active": True, "until": None})
    ('Keep Awake: Off', 'Keep Awake: On, until you turn it off')
    """
    from jacked.service.keep_awake_menu import TITLE, title

    if not state["active"]:
        return f"{TITLE}: Off"
    return title(state) if state.get("until") else f"{title(state)}, until you turn it off"


def _duration_option(_ctx, _param, value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    try:
        return parse_duration(value)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc


def _fail(message: str) -> NoReturn:
    console.print(f"[red][FAIL][/red] {escape(message)}", soft_wrap=True)
    raise SystemExit(1)


def _lid_may_be_covered() -> bool:
    """True on a Windows computer with a lid: only there a dead service leaves something behind."""
    from jacked.service.keep_awake_holds import has_lid

    return sys.platform == "win32" and has_lid()


def _fail_no_service(turning_off: bool = False) -> NoReturn:
    console.print(
        "[yellow]Jacked's service does not answer.[/yellow] "
        "It must be running to keep this computer awake.",
        soft_wrap=True,
    )
    if turning_off and _lid_may_be_covered():
        # The lid setting belongs to the computer: it outlives a service that was killed.
        console.print(DEAD_SERVICE_LID_TEXT, soft_wrap=True)
    console.print(f"  Recovery: [cyan]{service_start_command()}[/cyan]")
    raise SystemExit(1)


def _ask_service(request: Callable[[str], dict], *, turning_off: bool = False) -> dict:
    """The Keep Awake state that ``request`` gets from the running service.

    ``request`` takes the URL. No service, and a program on that port that is
    not Jacked, end the command, and so does a refusal of the service.
    """
    from http.client import HTTPException
    from urllib.error import HTTPError

    from jacked.hosted import exit_if_app_hosts_jacked
    from jacked.service.keep_awake_menu import failure_text
    from jacked.service.lifecycle import discover_service

    exit_if_app_hosts_jacked()
    endpoint = discover_service()
    if endpoint.port is None:
        _fail_no_service(turning_off)
    try:
        # Loopback always: the service of this computer, whatever host its record names.
        state = request(f"http://127.0.0.1:{endpoint.port}/api/keep-awake")
    except HTTPError as error:
        # The service started before an upgrade brought this route. Its page
        # catch-all answers a GET with 404, and a POST or a DELETE with 405.
        _fail(OLD_SERVICE_TEXT if error.code in (404, 405) else failure_text(error))
    except (OSError, ValueError, HTTPException) as exc:
        logger.debug("Keep Awake: the service gave no answer (%s)", type(exc).__name__)
        _fail_no_service(turning_off)
    if not isinstance(state, dict) or not isinstance(state.get("active"), bool):
        _fail_no_service(turning_off)  # another program answers on that port
    return state


@click.group(name="awake")
def awake_group():
    """Keep this computer awake while the jacked service runs."""


@awake_group.command(name="on")
@click.option(
    "--for",
    "minutes",
    metavar="DURATION",
    callback=_duration_option,
    help="How long: 90m, 2h, 1h30m or a number of minutes, up to 24 hours. Without it, until you turn it off.",
)
def awake_on(minutes: Optional[int]):
    """Keep this computer awake."""
    from jacked.service import loopback

    payload = {} if minutes is None else {"minutes": minutes}
    state = _ask_service(lambda url: loopback.send_json(url, "POST", payload))
    if not state["active"]:
        _fail(state.get("error") or state.get("note") or state_line(state))
    console.print(f"[green][OK][/green] {escape(state_line(state))}", soft_wrap=True)
    if state.get("note"):
        console.print(escape(state["note"]), soft_wrap=True)


@awake_group.command(name="off")
def awake_off():
    """Let this computer sleep again."""
    from jacked.service import loopback

    state = _ask_service(lambda url: loopback.send_json(url, "DELETE", None), turning_off=True)
    console.print(f"[green][OK][/green] {escape(state_line(state))}", soft_wrap=True)


@awake_group.command(name="status")
@click.option("--json", "as_json", is_flag=True, help="Print the state as JSON.")
def awake_status(as_json: bool):
    """Show whether this computer is kept awake, and until when."""
    from jacked.service import loopback

    state = _ask_service(loopback.get_json)
    if as_json:
        click.echo(json.dumps(state))
        return
    console.print(escape(state_line(state)), soft_wrap=True)
    shows_note = state["active"] or not state.get("supported", True)
    detail = state.get("error") or (state.get("note") if shows_note else None)
    if detail:
        console.print(escape(detail), soft_wrap=True)
