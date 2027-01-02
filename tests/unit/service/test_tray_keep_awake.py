"""The Keep Awake item of the tray menu, on the real pystray or on the fake (``tray_module``)."""

from unittest.mock import MagicMock

from jacked.service import keep_awake_menu


def test_the_keep_awake_submenu_runs_each_choice_and_hides_where_it_is_not_supported(tray_module):
    state = {"supported": True, "active": True, "until": None}
    chosen = []

    def noop():
        return None

    menu = tray_module.build_menu(
        port=9999, version="0.0.0", autostart_check=lambda: False, on_open_dashboard=noop,
        on_restart=noop, on_stop=noop, on_toggle_autostart=noop,
        keep_awake_state_fn=lambda: {**state, "supported": state["supported"]},
        on_keep_awake=lambda minutes, on: chosen.append((minutes, on)),
    )
    (item,) = [entry for entry in menu if entry.submenu is not None]
    assert item.text == "Keep Awake: On"
    entries = [entry for entry in item.submenu if entry is not tray_module.pystray.Menu.SEPARATOR]
    assert [entry.text for entry in entries] == [
        *(label for _minutes, label in keep_awake_menu.CHOICES), keep_awake_menu.OFF_LABEL,
    ]
    assert [entry.text for entry in entries if entry.checked] == ["Until I Turn It Off"]

    for entry in entries:
        entry(MagicMock())  # pystray runs this on a click
    assert chosen == [*((minutes, True) for minutes, _label in keep_awake_menu.CHOICES), (None, False)]

    assert entries[-1].enabled is True
    state["active"] = False
    assert entries[-1].enabled is False

    state["supported"] = False
    assert item.visible is False
    del state["supported"]  # the state function now raises KeyError
    assert item.visible is False
    assert [entry.text for entry in menu if entry.submenu is not None] == []


def test_the_tray_rebuilds_its_menu_when_keep_awake_changes_elsewhere(monkeypatch):
    """pystray builds the menu only in update_menu, so a change from the dashboard or the CLI must call it."""
    import threading

    from jacked.service import tray_menu

    stop = threading.Event()
    off, on = {"supported": True, "active": False}, {"supported": True, "active": True, "until": None}
    refused = {**off, "error": "The system refused."}  # the same title, but Turn Off must become usable
    states = iter([off, off, on, refused])

    def state():
        try:
            return next(states)
        except StopIteration:
            stop.set()
            return refused

    icon = MagicMock()
    watcher = tray_menu.KeepAwakeMenu(lambda: None, lambda: icon, MagicMock(), stop)
    monkeypatch.setattr(watcher, "state", state)
    monkeypatch.setattr(tray_menu, "WATCH_SECONDS", 0)
    watcher._watch()
    assert icon.update_menu.call_count == 3  # the first label, the change, the refusal
