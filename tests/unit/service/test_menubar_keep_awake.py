"""The Keep Awake submenu of the macOS menu bar.

``rumps`` installs only on macOS, so each test runs on a fake that follows
the source of rumps 0.4.0, and on the real ``rumps`` where it is installed.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jacked.service import keep_awake_menu, menubar_keep_awake

BASE = "http://127.0.0.1:8321"
LABELS = [label for _minutes, label in keep_awake_menu.CHOICES]
TIMED = {"supported": True, "active": True, "until": "2027-01-01T15:05:00+00:00"}
NO_END = {"supported": True, "active": True, "until": None}
OFF = {"supported": True, "active": False, "until": None}


class _FakeMenuItem(dict):
    """``rumps.MenuItem``: a dict of its submenu. The key of an item is its title when it is added."""

    def __init__(self, title, callback=None):
        super().__init__()
        self.title, self.callback, self.state, self.hidden = title, callback, 0, False

    def add(self, item):
        self["SeparatorMenuItem_1" if item is _SEPARATOR else item.title] = item

    def set_callback(self, callback):
        self.callback = callback


_SEPARATOR = object()
_FAKE = SimpleNamespace(MenuItem=_FakeMenuItem, separator=_SEPARATOR)


@pytest.fixture(params=["fake", "real"])
def rumps(request):
    return _FAKE if request.param == "fake" else pytest.importorskip("rumps")


def _checked(items):
    return [label for label in LABELS if items.parent[label].state]


def test_the_submenu_shows_the_state_it_is_given(rumps):
    items = menubar_keep_awake.build(rumps, BASE, send=None, notify=None)
    off = items.parent[keep_awake_menu.OFF_LABEL]

    assert list(items.parent) == [*LABELS, "SeparatorMenuItem_1", keep_awake_menu.OFF_LABEL]
    assert items.parent.hidden, "no state is known yet"

    menubar_keep_awake.apply_state(items, TIMED)
    assert not items.parent.hidden
    assert items.parent.title == keep_awake_menu.title(TIMED) != keep_awake_menu.TITLE
    assert _checked(items) == [] and off.callback is not None

    menubar_keep_awake.apply_state(items, NO_END)
    assert _checked(items) == [LABELS[-1]] and off.callback is not None

    menubar_keep_awake.apply_state(items, OFF)
    assert not items.parent.hidden and items.parent.title == keep_awake_menu.TITLE
    assert _checked(items) == [] and off.callback is None

    for unusable in ({**OFF, "supported": False}, None):
        menubar_keep_awake.apply_state(items, OFF)
        menubar_keep_awake.apply_state(items, unusable)
        assert items.parent.hidden


def test_a_click_makes_its_change_and_shows_the_new_state_at_once(rumps):
    sent, notes, answers = [], [], []

    def send(url, method, payload):
        sent.append((url, method, payload))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def click(label):
        item = items.parent[label]
        item.callback(item)

    items = menubar_keep_awake.build(rumps, BASE, send=send, notify=notes.append)
    menubar_keep_awake.apply_state(items, OFF)
    url = BASE + "/api/keep-awake"

    for minutes, label in keep_awake_menu.CHOICES:
        state = NO_END if minutes is None else TIMED
        answers.append(state)
        click(label)
        assert sent.pop() == (url, "POST", {} if minutes is None else {"minutes": minutes})
        assert items.parent.title == keep_awake_menu.title(state)

    answers.append(TimeoutError())
    click(keep_awake_menu.OFF_LABEL)
    assert sent.pop() == (url, "DELETE", None)
    assert notes == [keep_awake_menu.FAILED_TEXT]
    assert items.parent.title == keep_awake_menu.title(NO_END), "a failed change must not look done"

    answers.append(OFF)
    click(keep_awake_menu.OFF_LABEL)
    assert sent == [(url, "DELETE", None)]
    assert items.parent.title == keep_awake_menu.TITLE
