"""The Keep Awake submenu of the macOS menu bar (``jacked.service.menubar_mac``).

The words and the action are in ``jacked.service.keep_awake_menu``, which the
tray uses too. This module makes the ``rumps`` items and sets them to a state.
It takes ``rumps`` as an argument, so it imports and runs on every system.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional

from jacked.service import keep_awake_menu

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KeepAwakeItems:
    """The ``rumps`` items of the submenu. ``parent`` goes into the menu of the app.

    The items are held here because ``rumps`` finds an item by the title it
    had when it was added, and the title of ``parent`` changes.
    """

    parent: Any
    choices: tuple[tuple[Optional[int], Any], ...]
    off: Any
    turn_off: Callable[[Any], None]


def build(
    rumps: Any,
    base_url: str,
    *,
    send: Callable[[str, str, Optional[dict]], dict],
    notify: Callable[[str], object],
) -> KeepAwakeItems:
    """Make the submenu. It stays hidden until ``apply_state`` gets a state that supports it.

    A click calls the dashboard from the menu callback, as the Auto-swap item
    does, and shows the new state at once.
    """

    def on_click(on: bool, minutes: Optional[int] = None) -> Callable[[Any], None]:
        def callback(_sender: Any) -> None:
            state = keep_awake_menu.change(base_url, on=on, minutes=minutes, send=send, notify=notify)
            if state:
                apply_state(items, state)

        return callback

    parent = rumps.MenuItem(keep_awake_menu.TITLE)
    choices = []
    for minutes, label in keep_awake_menu.CHOICES:
        item = rumps.MenuItem(label, callback=on_click(True, minutes))
        parent.add(item)
        choices.append((minutes, item))
    parent.add(rumps.separator)
    off = rumps.MenuItem(keep_awake_menu.OFF_LABEL)
    parent.add(off)
    items = KeepAwakeItems(parent, tuple(choices), off, on_click(False))
    apply_state(items, None)
    return items


def apply_state(items: KeepAwakeItems, state: Optional[dict]) -> None:
    """Show ``state``, the status of ``jacked.service.keep_awake`` (None when it is not known).

    With no state, or on a system that jacked cannot keep awake, the submenu
    hides. It does not go gray: ``rumps`` grays an item by taking its action
    away, and nothing here touches the action of an item that opens a submenu.
    A failure is logged and never stops the refresh of the menu bar.
    """
    try:
        items.parent.hidden = not (state and state.get("supported"))
        items.parent.title = keep_awake_menu.title(state)
        for minutes, item in items.choices:
            item.state = 1 if keep_awake_menu.is_chosen(state, minutes) else 0
        # Also after a refusal: Turn Off clears the error and the stored state.
        items.off.set_callback(items.turn_off if state and (state.get("active") or state.get("error")) else None)
    except Exception:  # noqa: BLE001 - the pill refresh must go on
        logger.exception("Keep Awake menu refresh failed")
