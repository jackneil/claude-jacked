"""The right-click menu of the Windows and Linux tray (pystray).

:func:`build_menu` describes the menu, and ``jacked.service.tray`` re-exports
it. :class:`KeepAwakeMenu` is what the Keep Awake item reads and runs. The
macOS menu bar does not use this module.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Optional

from jacked.service import keep_awake, keep_awake_menu, loopback

if TYPE_CHECKING:
    import pystray

logger = logging.getLogger(__name__)

# How often the tray compares the Keep Awake label with the one it shows.
WATCH_SECONDS = 5.0


def build_menu(
    port: int,
    version: str,
    autostart_check,
    on_open_dashboard,
    on_restart,
    on_stop,
    on_toggle_autostart,
    version_text_fn=None,
    version_click_fn=None,
    version_enabled_fn=None,
    on_check_for_updates=None,
    last_check_text_fn=None,
    check_in_progress_fn=None,
    started_at_text_fn=None,
    usage_text_fn=None,
    overlay_text_fn=None,
    on_toggle_overlay=None,
    keep_awake_state_fn=None,
    on_keep_awake=None,
) -> pystray.Menu:
    """Build the tray right-click menu.

    Open Dashboard is the default item (#232i). On a left click, the
    backends with a click action (Windows, GTK and the Xorg fallback) run
    the default item. Windows and GTK show the default item in bold. The
    AppIndicator backend opens the menu on a left click instead.

    Args:
        autostart_check: Callable returning bool — evaluated each time
            the menu is shown, so toggle changes are reflected live.
        version_text_fn: Optional callable returning the version menu
            label (e.g. "v0.41.0" or "Update to v0.42.0 ->").
        version_click_fn: Optional callback invoked when the user clicks
            the version menu item.
        version_enabled_fn: Optional callable returning bool — gates
            whether the version item is clickable (outdated only).
        on_check_for_updates: Optional callback for a "Check for updates"
            menu item that forces a fresh PyPI poll bypassing the cache.
        last_check_text_fn: Optional callable returning a human-readable
            "Last checked: Xm ago" / "Checking PyPI..." / "Last checked:
            never" label. Shown under the version item so users with
            system notifications muted can still see the check happened.
        check_in_progress_fn: Optional callable returning bool — True
            while a manual PyPI check is in flight. Disables "Check for
            updates..." during the check so double-clicks don't pile up.
        usage_text_fn: Optional callable returning the usage line of the
            active account. Shown under the header, because the Linux
            backends have no hover tooltip.
        keep_awake_state_fn: Optional callable returning the status of
            ``jacked.service.keep_awake``. The Keep Awake item needs this
            one and ``on_keep_awake``.
        on_keep_awake: Optional callback, called as
            ``on_keep_awake(minutes, on)``. No minutes is no end.
    """
    # Read here and not at import: the tray module guards the pystray import
    # (a backend that cannot load), and it imports this module.
    from jacked.service import tray

    pystray = tray.pystray

    if version_text_fn is not None:
        version_item = pystray.MenuItem(
            lambda _: version_text_fn(),
            version_click_fn,
            enabled=lambda _: version_enabled_fn(),
        )
    else:
        version_item = pystray.MenuItem(f"v{version}", None, enabled=False)

    items = [pystray.MenuItem("JACKED", None, enabled=False)]
    if usage_text_fn is not None:
        items.append(pystray.MenuItem(lambda _: usage_text_fn(), None, enabled=False))
    items.append(pystray.MenuItem(f"Running on :{port}", None, enabled=False))
    if started_at_text_fn is not None:
        items.append(
            pystray.MenuItem(
                lambda _: started_at_text_fn(),
                None,
                enabled=False,
            )
        )
    items.extend([
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open Dashboard", on_open_dashboard, default=True),
        *([pystray.MenuItem(lambda _: overlay_text_fn(), on_toggle_overlay)] if overlay_text_fn is not None and on_toggle_overlay is not None else []),
        *([_keep_awake_item(pystray, keep_awake_state_fn, on_keep_awake)] if keep_awake_state_fn is not None and on_keep_awake is not None else []),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Restart", on_restart),
        pystray.MenuItem("Stop", on_stop),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Start on Login", on_toggle_autostart, checked=lambda _: autostart_check()),
        pystray.Menu.SEPARATOR,
        version_item,
    ])
    if last_check_text_fn is not None:
        items.append(
            pystray.MenuItem(lambda _: last_check_text_fn(), None, enabled=False)
        )
    if on_check_for_updates is not None:
        if check_in_progress_fn is not None:
            items.append(
                pystray.MenuItem(
                    "Check for updates...",
                    on_check_for_updates,
                    enabled=lambda _: not check_in_progress_fn(),
                )
            )
        else:
            items.append(pystray.MenuItem("Check for updates...", on_check_for_updates))

    return pystray.Menu(*items)


def _known_state(state_fn: Callable[[], dict]) -> dict:
    """The Keep Awake status, or ``{}`` when it does not read: a bad read must not break the menu.

    >>> _known_state(lambda: {"supported": True})
    {'supported': True}
    >>> _known_state(lambda: 1 / 0)
    {}
    """
    try:
        return state_fn() or {}
    except Exception as exc:  # noqa: BLE001 - the other menu items must still show
        logger.debug("Tray: the Keep Awake state did not read (%s)", type(exc).__name__)
        return {}


def _keep_awake_item(pystray, state_fn: Callable[[], dict], on_choose: Callable[[Optional[int], bool], object]):
    """The Keep Awake item and its submenu. Hidden when this system cannot do it or the state does not read.

    Each action is a closure with no parameter. pystray counts the parameters
    of an action, so a ``minutes=minutes`` default would receive the icon.
    """

    def state() -> dict:
        return _known_state(state_fn)

    def choice(minutes: Optional[int], label: str):
        return pystray.MenuItem(
            label,
            lambda: on_choose(minutes, True),
            checked=lambda _: keep_awake_menu.is_chosen(state(), minutes),
            radio=True,
        )

    submenu = pystray.Menu(
        *(choice(minutes, label) for minutes, label in keep_awake_menu.CHOICES),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            keep_awake_menu.OFF_LABEL,
            lambda: on_choose(None, False),
            # Also after a refusal: Turn Off clears the error and the stored state.
            enabled=lambda _: bool(state().get("active") or state().get("error")),
        ),
    )
    return pystray.MenuItem(
        lambda _: keep_awake_menu.title(state()),
        submenu,
        visible=lambda _: bool(state().get("supported")),
    )


class KeepAwakeMenu:
    """What the Keep Awake item of the tray reads and runs.

    The tray process hosts the service (uvicorn runs in one of its threads),
    so the state is read from the keeper of this process. A change goes
    through the API, as every other tray item that changes something.

    *get_base_url* gives None while the service is not ready. *notify* is
    called as ``notify(icon, title, message)``.

    >>> shown = []
    >>> menu = KeepAwakeMenu(lambda: None, lambda: None, lambda _icon, *text: shown.append(text), threading.Event())
    >>> menu._change(60, True); shown
    [('Jacked', 'Keep Awake did not change. Jacked is still starting. Try again in a moment.')]
    """

    def __init__(
        self,
        get_base_url: Callable[[], Optional[str]],
        get_icon: Callable[[], Any],
        notify: Callable[[Any, str, str], None],
        stop_event: threading.Event,
    ) -> None:
        self._get_base_url = get_base_url
        self._get_icon = get_icon
        self._notify = notify
        self._stop_event = stop_event

    def state(self) -> dict:
        """The status of the keeper of this process."""
        return keep_awake.KEEPER.status()

    def choose(self, minutes: Optional[int], on: bool) -> None:
        """Run a menu choice on a worker thread: the menu thread must not wait for the service."""
        threading.Thread(
            target=self._change, args=(minutes, on), name="jacked-keep-awake-change", daemon=True
        ).start()

    def _change(self, minutes: Optional[int], on: bool) -> None:
        base = self._get_base_url()
        if base is None:
            logger.warning("Keep Awake: the change was not sent, the service is not ready")
            self._tell(keep_awake_menu.NOT_READY_TEXT)
            return
        keep_awake_menu.change(base, on=on, minutes=minutes, send=loopback.send_json, notify=self._tell)
        self._refresh_menu()

    def _tell(self, message: str) -> None:
        try:
            self._notify(self._get_icon(), "Jacked", message)
        except Exception as exc:  # noqa: BLE001 - a backend can refuse a notification
            logger.warning("Keep Awake: the notification was refused (%s)", type(exc).__name__)

    def _refresh_menu(self) -> None:
        icon = self._get_icon()
        if icon is None:
            return
        try:
            icon.update_menu()
        except Exception as exc:  # noqa: BLE001 - some pystray backends fail during shutdown
            logger.debug("Tray menu refresh skipped (%s)", type(exc).__name__)

    def start(self) -> None:
        """Keep the item current when something else changes the state, where Keep Awake is supported.

        pystray builds the menu in ``update_menu`` and not when it opens. So
        a change from the dashboard or ``jacked awake``, and a time that runs
        out, would leave the old label and the old Turn Off state there.
        """
        if _known_state(self.state).get("supported"):
            threading.Thread(target=self._watch, name="jacked-keep-awake-menu", daemon=True).start()

    def _watch(self) -> None:
        shown = None
        while not self._stop_event.is_set():
            state = _known_state(self.state)
            # The title, and what decides whether Turn Off can be clicked.
            label = (keep_awake_menu.title(state), bool(state.get("active") or state.get("error")))
            if label != shown:
                shown = label
                self._refresh_menu()
            self._stop_event.wait(WATCH_SECONDS)
