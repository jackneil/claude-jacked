"""The actions of the macOS menu bar items that change something through the dashboard.

``jacked.service.menubar_mac`` calls these functions. They take the HTTP
helpers and the notification as arguments, so a test drives them against the
real app.

The menu bar calls the dashboard at 127.0.0.1 with no forwarding header. The
dashboard cannot tell that request from a tailnet device that a raw TCP
forward relays (``jacked.api.remote_access.why_not_local``), so under that
lock it refuses a change from the menu bar too, and it starts an account sign-in
as a manual flow, which opens no browser. These actions show the reason and
the next step to the user (review V6 of PR-2). They never go around the lock.
"""

from __future__ import annotations

import json
import logging
import urllib.error
from collections.abc import Callable

logger = logging.getLogger(__name__)

# The copy when the dashboard refuses a change and sends no message of its own.
# No em-dash: the text is user-facing.
REFUSED_TEXT = "The dashboard refused this change. Open the dashboard to see why."
# The copy when the dashboard starts a sign-in that the menu bar cannot finish.
ADD_IN_DASHBOARD_TEXT = (
    "jacked cannot open a sign-in window from the menu bar while it counts a raw TCP "
    "forward to this dashboard. Add the account in the dashboard: it shows the sign-in link."
)
# The largest body of a refusal that the menu bar reads.
_MAX_BODY_BYTES = 64 * 1024


def refusal_text(error: BaseException) -> str | None:
    """The message of a 403 from the dashboard, else None for any other failure.

    >>> import io, urllib.error
    >>> body = io.BytesIO(b'{"error": {"message": "Not from here.", "code": "RAW_TCP_FORWARD"}}')
    >>> refusal_text(urllib.error.HTTPError("http://127.0.0.1:8321/x", 403, "Forbidden", {}, body))
    'Not from here.'
    >>> refusal_text(urllib.error.HTTPError("http://127.0.0.1:8321/x", 403, "Forbidden", {}, io.BytesIO(b"<html>")))
    'The dashboard refused this change. Open the dashboard to see why.'
    >>> refusal_text(urllib.error.HTTPError("http://127.0.0.1:8321/x", 500, "Error", {}, io.BytesIO(b"")))
    >>> refusal_text(TimeoutError())
    """
    if not isinstance(error, urllib.error.HTTPError) or error.code != 403:
        return None
    try:
        body = json.loads(error.read(_MAX_BODY_BYTES).decode("utf-8"))
    except (OSError, ValueError):
        return REFUSED_TEXT
    detail = body.get("error") if isinstance(body, dict) else None
    message = detail.get("message") if isinstance(detail, dict) else None
    return message if isinstance(message, str) and message.strip() else REFUSED_TEXT


def add_account(
    base_url: str,
    *,
    send: Callable[[str, str, dict], dict],
    open_url: Callable[[str], object],
    notify: Callable[[str], object],
) -> None:
    """Start the account sign-in. When the dashboard cannot open the sign-in window, open the dashboard.

    A browser flow opens its own window. A manual flow (``mode`` is
    ``manual``) opens nothing, so the menu bar tells the user why and opens
    the dashboard, where the user starts the sign-in with its link. The
    manual flow that this call started expires on its own (``OAuthFlow``).
    """
    try:
        result = send(base_url + "/api/auth/accounts/add", "POST", {})
    except Exception:
        logger.exception("Add-account flow failed; opening dashboard instead")
        open_url(base_url)
        return
    if result.get("mode") == "manual":
        logger.warning("Add account: the dashboard started a manual sign-in, so the menu bar opens the dashboard")
        notify(ADD_IN_DASHBOARD_TEXT)
        open_url(base_url)


def toggle_auto_swap(
    base_url: str,
    *,
    get: Callable[[str], dict],
    send: Callable[[str, str, dict], dict],
    notify: Callable[[str], object],
) -> bool | None:
    """Turn auto-swap on or off. The new state, or None when it did not change.

    A refusal (403) shows the dashboard's own message. The log line names
    only that the dashboard refused: the message stays out of the log.
    """
    url = base_url + "/api/settings/swap-settings"
    try:
        settings = get(url)
        settings["auto_swap_enabled"] = not bool(settings.get("auto_swap_enabled"))
        send(url, "PUT", settings)
    except Exception as error:
        text = refusal_text(error)
        if text is None:
            logger.exception("Auto-swap toggle failed")
        else:
            logger.warning("Auto-swap toggle: the dashboard refused the change (403)")
            notify(text)
        return None
    return settings["auto_swap_enabled"]
