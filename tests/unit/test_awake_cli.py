"""``jacked awake`` asks the running service (the forms of a duration are doctests of ``jacked.awake_cli``)."""

from __future__ import annotations

import io
import urllib.error

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.service import loopback
from jacked.service.instance_models import Discovery

URL = "http://127.0.0.1:8321/api/keep-awake"
NOTE = "The power button and the Sleep menu still put this computer to sleep."


@pytest.fixture
def service(monkeypatch):
    """A fake service. ``sent`` holds each request, and ``fail`` raises in place of an answer."""

    class Service:
        def __init__(self):
            self.sent: list = []
            self.fail: Exception | None = None

        def answer(self, url, method="GET", payload=None, **_kwargs):
            self.sent.append((url, method, payload))
            if self.fail is not None:
                raise self.fail
            return {"supported": True, "active": method == "POST", "until": None, "note": NOTE, "error": None}

    fake = Service()
    monkeypatch.setattr(loopback, "get_json", fake.answer)
    monkeypatch.setattr(loopback, "send_json", fake.answer)
    monkeypatch.setattr(
        "jacked.service.lifecycle.discover_service", lambda: Discovery("127.0.0.1", 8321, "default")
    )
    monkeypatch.setattr("jacked.hosted.exit_if_app_hosts_jacked", lambda: None)
    # The real one reads the autostart state of this machine.
    monkeypatch.setattr("jacked.awake_cli.service_start_command", lambda: "jacked service start")
    return fake


def test_on_sends_the_minutes_or_an_empty_body_for_no_end(service):
    timed = CliRunner().invoke(main, ["awake", "on", "--for", "2h"])
    no_end = CliRunner().invoke(main, ["awake", "on"])
    assert (timed.exit_code, no_end.exit_code) == (0, 0), timed.output + no_end.output
    assert service.sent == [(URL, "POST", {"minutes": 120}), (URL, "POST", {})]
    assert "Keep Awake: On, until you turn it off" in no_end.output
    assert NOTE in no_end.output.splitlines()


@pytest.mark.parametrize("command", ["on", "off", "status"])
def test_no_service_says_that_it_must_run_and_exits_1(service, command, monkeypatch):
    monkeypatch.setattr("jacked.awake_cli._lid_may_be_covered", lambda: True)  # a Windows laptop
    service.fail = urllib.error.URLError(ConnectionRefusedError())
    result = CliRunner().invoke(main, ["awake", command])
    assert result.exit_code == 1
    assert "It must be running to keep this computer awake." in result.output
    assert "Recovery: jacked service start" in result.output
    # Only the lid setting outlives a dead service, and only off is the wish to end it.
    says_lid = "a closed lid may still do nothing" in result.output.replace("\n", " ")
    assert says_lid == (command == "off")


@pytest.mark.parametrize(("command", "code"), [("status", 404), ("on", 405), ("off", 405)])
def test_a_service_from_before_keep_awake_says_to_restart_it(service, command, code):
    """An older service has only its page catch-all on this path: 404 for a GET, 405 for a write."""
    service.fail = urllib.error.HTTPError(URL, code, "no such route", None, io.BytesIO(b"{}"))
    result = CliRunner().invoke(main, ["awake", command])
    assert result.exit_code == 1
    assert "jacked service restart" in result.output.replace("\n", " ")


def test_a_bad_duration_is_a_usage_error_and_sends_nothing(service):
    result = CliRunner().invoke(main, ["awake", "on", "--for", "25h"])
    assert result.exit_code == 2
    assert "24 hours" in result.output and "1h30m" in result.output
    assert service.sent == []
