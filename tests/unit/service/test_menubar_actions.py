"""The macOS menu bar items under the raw TCP forward lock (review V6 of PR-2).

The menu bar calls the dashboard at 127.0.0.1 with no forwarding header, so
under the lock the dashboard refuses its Auto-swap change and starts its
Add account sign-in as a manual flow. At 2dcaf344 both items did nothing
and showed no reason. These tests drive the real app through an adapter
that fails as urllib fails (an HTTPError with the real body), with the
lock on and with it off.
"""

from __future__ import annotations

import io
import logging
import urllib.error
from urllib.parse import urlsplit

import pytest
from starlette.testclient import TestClient

from jacked.api.main import app
from jacked.api.remote_access import RAW_TCP_FORWARD_MESSAGE
from jacked.service import menubar_actions
from tests.unit.api.test_local_request import _remote_access, db, started_flows  # noqa: F401 - fixtures

BASE = "http://127.0.0.1:8321"
FORWARD = {"TCP": {"8321": {"TCPForward": "127.0.0.1:8321"}}}


class _Loopback:
    """``loopback.get_json`` and ``send_json`` over the real app, as the menu bar calls them."""

    def __init__(self):
        self.client = TestClient(app, client=("127.0.0.1", 50000))

    def _answer(self, url, response):
        if response.status_code >= 400:
            raise urllib.error.HTTPError(url, response.status_code, response.reason_phrase, response.headers, io.BytesIO(response.content))
        return response.json()

    def get(self, url):
        return self._answer(url, self.client.get(urlsplit(url).path))

    def send(self, url, method, payload):
        return self._answer(url, self.client.request(method, urlsplit(url).path, json=payload))


@pytest.fixture
def loopback(db):  # noqa: F811
    _remote_access(db, False)
    return _Loopback()


def test_auto_swap_under_the_lock_shows_the_reason_of_the_dashboard(loopback, db, tailscale_serve_config, caplog):  # noqa: F811
    tailscale_serve_config(FORWARD)
    before = db.get_setting("auto_swap_enabled")
    notes = []
    caplog.set_level(logging.WARNING, logger="jacked.service.menubar_actions")

    state = menubar_actions.toggle_auto_swap(BASE, get=loopback.get, send=loopback.send, notify=notes.append)

    assert state is None
    assert notes == [RAW_TCP_FORWARD_MESSAGE]
    assert db.get_setting("auto_swap_enabled") == before
    lines = [r.getMessage() for r in caplog.records if r.name == "jacked.service.menubar_actions"]
    assert lines == ["Auto-swap toggle: the dashboard refused the change (403)"]


def test_auto_swap_with_no_lock_changes_the_setting_and_shows_nothing(loopback, db):  # noqa: F811
    notes = []
    first = menubar_actions.toggle_auto_swap(BASE, get=loopback.get, send=loopback.send, notify=notes.append)
    second = menubar_actions.toggle_auto_swap(BASE, get=loopback.get, send=loopback.send, notify=notes.append)

    assert isinstance(first, bool) and second is (not first)
    assert notes == []


def test_add_account_under_the_lock_opens_the_dashboard_and_says_why(loopback, started_flows, tailscale_serve_config):  # noqa: F811
    tailscale_serve_config(FORWARD)
    opened, notes = [], []

    menubar_actions.add_account(BASE, send=loopback.send, open_url=opened.append, notify=notes.append)

    assert started_flows[0].manual is True
    assert opened == [BASE]
    assert notes == [menubar_actions.ADD_IN_DASHBOARD_TEXT]
    assert "\N{EM DASH}" not in menubar_actions.ADD_IN_DASHBOARD_TEXT


def test_add_account_with_no_lock_lets_the_flow_open_its_window(loopback, started_flows):  # noqa: F811
    opened, notes = [], []

    menubar_actions.add_account(BASE, send=loopback.send, open_url=opened.append, notify=notes.append)

    assert started_flows[0].manual is False
    assert opened == [] and notes == []


def test_add_account_that_fails_opens_the_dashboard():
    def fail(url, method, payload):
        raise urllib.error.URLError("connection refused")

    opened = []
    menubar_actions.add_account(BASE, send=fail, open_url=opened.append, notify=lambda text: None)
    assert opened == [BASE]


def test_the_menu_bar_handlers_call_the_actions():
    """menubar_mac keeps no copy of the old handler bodies."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[3] / "jacked/service/menubar_mac.py").read_text(encoding="utf-8")
    assert "menubar_actions.add_account(" in source
    assert "menubar_actions.toggle_auto_swap(" in source
    assert '"/api/auth/accounts/add"' not in source
