"""The Keep Awake menu of the tray and of the macOS menu bar: its choices, its labels and its action.

Both menus show the same items in the same words, so the words live here and
not in either menu. The action goes through the dashboard API, as every other
menu item that changes something (``jacked.service.menubar_actions``): the
service process holds the request, and a refusal shows its own message.
"""

from __future__ import annotations

import json
import logging
import urllib.error
from collections.abc import Callable
from datetime import datetime, tzinfo
from typing import Optional

logger = logging.getLogger(__name__)

TITLE = "Keep Awake"
OFF_LABEL = "Turn Off"
# (minutes, label). None is a hold with no end.
CHOICES: tuple[tuple[Optional[int], str], ...] = (
    (60, "For 1 Hour"),
    (120, "For 2 Hours"),
    (240, "For 4 Hours"),
    (480, "For 8 Hours"),
    (None, "Until I Turn It Off"),
)
# The copy when a change fails and the dashboard sends no message. No em-dash: it is user-facing.
FAILED_TEXT = "Keep Awake did not change. Open the dashboard to see why."
NOT_READY_TEXT = "Keep Awake did not change. Jacked is still starting. Try again in a moment."
_MAX_BODY_BYTES = 64 * 1024


def clock_text(when: datetime) -> str:
    """A time of day for a menu label, as ``3:05 PM``.

    >>> clock_text(datetime(2027, 1, 1, 15, 5)), clock_text(datetime(2027, 1, 1, 0, 30))
    ('3:05 PM', '12:30 AM')
    """
    return f"{when.hour % 12 or 12}:{when.minute:02d} {'AM' if when.hour < 12 else 'PM'}"


def title(state: Optional[dict], *, zone: Optional[tzinfo] = None, today: Optional[datetime] = None) -> str:
    """The label of the menu: what Keep Awake does now.

    ``state`` is the status of ``jacked.service.keep_awake`` (None when it is
    not known). ``zone`` is the zone to show the end time in (the local zone
    when None), and ``today`` is the present time in that zone.

    >>> from datetime import timezone
    >>> title(None), title({"active": False})
    ('Keep Awake', 'Keep Awake')
    >>> title({"active": True, "until": None})
    'Keep Awake: On'
    >>> now = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
    >>> title({"active": True, "until": "2027-01-01T15:05:00+00:00"}, zone=timezone.utc, today=now)
    'Keep Awake: Until 3:05 PM'
    >>> title({"active": True, "until": "2027-01-02T01:00:00+00:00"}, zone=timezone.utc, today=now)
    'Keep Awake: Until 1:00 AM Sat'
    >>> title({"active": True, "until": "not a time"})
    'Keep Awake: On'
    """
    if not state or not state.get("active"):
        return TITLE
    try:
        ends = datetime.fromisoformat(str(state.get("until"))).astimezone(zone)
    except (ValueError, OSError, OverflowError):  # also a time that the local clock cannot show
        return f"{TITLE}: On"
    now = today if today is not None else datetime.now(ends.tzinfo)
    day = "" if ends.date() == now.date() else f" {ends:%a}"
    return f"{TITLE}: Until {clock_text(ends)}{day}"


def is_chosen(state: Optional[dict], minutes: Optional[int]) -> bool:
    """True for the item to check: only "until I turn it off" has a fixed meaning while a hold runs.

    A timed hold counts down, so no "for N hours" item stays true; the title
    says when it ends.

    >>> is_chosen({"active": True, "until": None}, None), is_chosen({"active": True, "until": None}, 60)
    (True, False)
    >>> is_chosen({"active": True, "until": "2027-01-01T15:05:00+00:00"}, None), is_chosen(None, None)
    (False, False)
    """
    return bool(state and state.get("active") and state.get("until") is None and minutes is None)


def failure_text(error: BaseException) -> str:
    """The message of a refused or failed change, for a notification.

    >>> import io
    >>> body = io.BytesIO(b'{"error": {"message": "The system refused.", "code": "KEEP_AWAKE_FAILED"}}')
    >>> failure_text(urllib.error.HTTPError("http://127.0.0.1:8321/x", 500, "Error", {}, body))
    'The system refused.'
    >>> failure_text(urllib.error.HTTPError("http://127.0.0.1:8321/x", 500, "Error", {}, io.BytesIO(b"<html>")))
    'Keep Awake did not change. Open the dashboard to see why.'
    >>> failure_text(TimeoutError())
    'Keep Awake did not change. Open the dashboard to see why.'
    """
    if not isinstance(error, urllib.error.HTTPError):
        return FAILED_TEXT
    try:
        body = json.loads(error.read(_MAX_BODY_BYTES).decode("utf-8"))
    except (OSError, ValueError):
        return FAILED_TEXT
    detail = body.get("error") if isinstance(body, dict) else None
    message = detail.get("message") if isinstance(detail, dict) else None
    return message if isinstance(message, str) and message.strip() else FAILED_TEXT


def change(
    base_url: str,
    *,
    on: bool,
    minutes: Optional[int] = None,
    send: Callable[[str, str, Optional[dict]], dict],
    notify: Callable[[str], object],
) -> Optional[dict]:
    """Turn Keep Awake on (for ``minutes``, or with no end) or off. The new state, or None when it did not change.

    A failure shows the dashboard's own message. The log line names only the
    kind of failure and its HTTP status: the message stays out of the log.
    """
    url = base_url + "/api/keep-awake"
    try:
        if not on:
            return send(url, "DELETE", None)
        return send(url, "POST", {} if minutes is None else {"minutes": minutes})
    except Exception as error:  # noqa: BLE001 - every failure ends in one notification
        status = error.code if isinstance(error, urllib.error.HTTPError) else "no HTTP status"
        logger.warning("Keep Awake: the change failed (%s, %s)", type(error).__name__, status)
        notify(failure_text(error))
        return None
