"""A raw TCP forward of tailscale serve makes every request not local, at each site.

The forward comes from ``jacked.service.serve_forward``. Moved from
test_local_request.py.
"""

from __future__ import annotations

import json
import logging
import subprocess

import pytest

from tests.unit.api.test_local_request import (
    HOOK,
    LOCAL,
    TAILNET_IP,
    _client,
    _remote_access,
    db,  # noqa: F401 - fixture
    settings_writes,  # noqa: F401 - fixture
    started_flows,  # noqa: F401 - fixture
)
from tests._tailscale_fixtures import with_status


# --- A raw TCP forward of tailscale serve (jacked.service.serve_forward) ----
# `tailscale serve --tcp` relays raw TCP with no header, so a tailnet device
# connects as a plain 127.0.0.1 request. While such a forward goes to the
# service port (8321 here), no request is local. The configs follow
# tailscale's ipn/serve.go types, with example host names.

SERVE_HOST = "studio.tailnet-example.ts.net"
RAW_TCP_FORWARDS = {
    "top level": {"TCP": {"8321": {"TCPForward": "127.0.0.1:8321"}}},
    "Foreground session": {
        "Foreground": {
            "session-1": {
                "TCP": {"443": {"TCPForward": "localhost:8321", "TerminateTLS": SERVE_HOST}}
            }
        }
    },
    "Services": {"Services": {"svc:dashboard": {"TCP": {"443": {"TCPForward": "[::1]:8321"}}}}},
}
STILL_LOCAL = {
    "no serve config": {},
    # `tailscale serve --bg 8321`: the Web proxy goes to the same port, and
    # each request carries forwarding headers.
    "HTTP mode": {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {f"{SERVE_HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8321"}}}},
    },
    "a forward to another port": {"TCP": {"5432": {"TCPForward": "127.0.0.1:5432"}}},
}


@with_status
def _no_cli(args, timeout):
    raise FileNotFoundError(2, "No such file or directory", "tailscale")


@with_status
def _cli_exit_one(args, timeout):
    return subprocess.CompletedProcess(["tailscale", *args], 1, "", "")


@with_status
def _cli_time_out(args, timeout):
    raise subprocess.TimeoutExpired(["tailscale", *args], timeout)


@with_status
def _cli_bad_json(args, timeout):
    return subprocess.CompletedProcess(["tailscale", *args], 0, "{not json", "")


@with_status
def _cli_no_daemon(args, timeout):
    return subprocess.CompletedProcess(
        ["tailscale", *args], 1, "", "failed to connect to local tailscaled; it doesn't appear to be running\n"
    )


# No CLI and no tailscaled are good answers: nothing can relay.
NO_RELAY = {"no CLI": _no_cli, "tailscaled not running": _cli_no_daemon}
NO_ANSWER = {
    "non-zero exit": _cli_exit_one,
    "time-out": _cli_time_out,
    "bad JSON": _cli_bad_json,
}


@pytest.mark.parametrize("forward", sorted(RAW_TCP_FORWARDS))
def test_a_raw_tcp_forward_refuses_a_plain_local_write(
    db, settings_writes, caplog, tailscale_serve_config, forward  # noqa: F811
):
    tailscale_serve_config(RAW_TCP_FORWARDS[forward])
    _remote_access(db, False)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*LOCAL).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    # Review M2: the forward has its own reason and copy, never "turn on
    # remote access" for the owner on the host.
    assert response.json()["error"]["code"] == "RAW_TCP_FORWARD"
    assert settings_writes == []
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1
    assert "for client 127.0.0.1: raw_tcp_forward" in denied[0]
    assert "raw tcp forward from tailscale serve" in denied[0]


@pytest.mark.parametrize("forward", sorted(RAW_TCP_FORWARDS))
def test_a_raw_tcp_forward_refuses_the_remote_access_grant(db, tailscale_serve_config, forward):  # noqa: F811
    from jacked.api.routes.settings_remote import _TCP_FORWARD_MESSAGE

    tailscale_serve_config(RAW_TCP_FORWARDS[forward])
    _remote_access(db, True, "all")
    client = _client(*LOCAL)

    status = client.get("/api/settings/remote-access").json()
    assert status["editable"] is False
    assert status["raw_tcp_forward"] is True
    fix = status["raw_tcp_forward_fix"]
    assert fix["http_mode"] == "tailscale serve --bg 8321"
    assert all(command.endswith(" off") for command in fix["off"])
    # A background forward has an off command; a foreground one says so.
    assert fix["foreground"] is (forward == "Foreground session")
    assert bool(fix["off"]) is (forward != "Foreground session")

    response = client.put(
        "/api/settings/remote-access", json={"enabled": False, "scope": "tailscale"}
    )
    assert response.status_code == 403, response.text
    assert response.json()["raw_tcp_forward"] is True
    assert response.json()["error"]["message"] == _TCP_FORWARD_MESSAGE
    assert client.post("/api/settings/remote-access/restart").status_code == 403
    assert db.get_setting("remote_access_enabled") == "true"
    assert db.get_setting("remote_access_scope") == "all"


@pytest.mark.parametrize("forward", sorted(RAW_TCP_FORWARDS))
def test_a_raw_tcp_forward_makes_an_oauth_flow_manual_with_no_activation(
    db, started_flows, tailscale_serve_config, forward  # noqa: F811
):
    tailscale_serve_config(RAW_TCP_FORWARDS[forward])
    _remote_access(db, False)

    response = _client(*LOCAL).post("/api/auth/accounts/add")

    assert response.status_code == 200, response.text
    assert started_flows[0].manual is True
    assert started_flows[0].allow_credential_activation is False


def _assert_local_and_says_no_forward(db, settings_writes, client):  # noqa: F811
    response = client.put("/api/claude-settings/raw", json=HOOK)
    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1
    status = client.get("/api/settings/remote-access").json()
    assert status["editable"] is True
    assert status["raw_tcp_forward"] is False
    assert status["raw_tcp_forward_fix"] is None


@pytest.mark.parametrize("config", sorted(STILL_LOCAL))
def test_a_serve_config_with_no_raw_forward_to_this_port_keeps_local_local(
    db, settings_writes, tailscale_serve_config, config  # noqa: F811
):
    tailscale_serve_config(STILL_LOCAL[config])
    _remote_access(db, False)

    _assert_local_and_says_no_forward(db, settings_writes, _client(*LOCAL))


@pytest.mark.parametrize("answer", sorted(NO_RELAY))
def test_no_cli_or_no_tailscaled_keeps_local_local(db, settings_writes, tailscale_serve_config, answer):  # noqa: F811
    tailscale_serve_config(NO_RELAY[answer])
    _remote_access(db, False)

    _assert_local_and_says_no_forward(db, settings_writes, _client(*LOCAL))


@pytest.mark.parametrize("failure", sorted(NO_ANSWER))
def test_no_answer_from_the_cli_keeps_local_local(
    db, settings_writes, caplog, tailscale_serve_config, failure  # noqa: F811
):
    """Unknown keeps the old rule, and one INFO line names the cause type."""
    caplog.set_level(logging.INFO, logger="jacked.service.serve_forward")
    tailscale_serve_config(NO_ANSWER[failure])
    _remote_access(db, False)

    _assert_local_and_says_no_forward(db, settings_writes, _client(*LOCAL))

    infos = [r for r in caplog.records if r.name == "jacked.service.serve_forward"]
    assert len(infos) == 1
    assert infos[0].levelno == logging.INFO
    assert "Could not read the tailscale serve config" in infos[0].getMessage()


def test_a_forward_stays_refused_when_the_cli_then_times_out(
    db, settings_writes, tailscale_serve_config  # noqa: F811
):
    """Fail closed at a site: the forward was seen, then the CLI times out."""
    answers = [RAW_TCP_FORWARDS["top level"], _cli_time_out]

    @with_status
    def run(args, timeout):
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if callable(answer):
            return answer(args, timeout)
        return subprocess.CompletedProcess(["tailscale", *args], 0, json.dumps(answer), "")

    probe = tailscale_serve_config(run)
    _remote_access(db, False)
    client = _client(*LOCAL)

    assert client.put("/api/claude-settings/raw", json=HOOK).status_code == 403
    probe.refresh()  # the next check: the CLI times out
    response = client.put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    assert settings_writes == []
    assert client.get("/api/settings/remote-access").json()["raw_tcp_forward"] is True


# --- Review I1: under a raw TCP forward, no remote authorization for a request
# that came in through this machine, whatever the scope ------------------------

TAILNET_XFF = {"X-Forwarded-For": TAILNET_IP}
RELAYED = {"no header": {}, "tailnet X-Forwarded-For": TAILNET_XFF}
OWN_TAILNET = "100.64.12.7"


@pytest.mark.parametrize("relayed", sorted(RELAYED))
@pytest.mark.parametrize("scope", ["tailscale", "all"])
def test_a_relayed_write_under_a_forward_is_refused_whatever_the_scope(
    db, settings_writes, caplog, tailscale_serve_config, scope, relayed  # noqa: F811
):
    """The relayed client wrote its own X-Forwarded-For, and uvicorn trusts it
    from 127.0.0.1: before the fix, scope tailscale allowed the tailnet value
    and scope all allowed the plain 127.0.0.1."""
    from jacked.api.remote_access import RAW_TCP_FORWARD_MESSAGE

    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, scope)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(("127.0.0.1", 50000), RELAYED[relayed]).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "RAW_TCP_FORWARD"
    assert error["message"] == RAW_TCP_FORWARD_MESSAGE
    assert "Turn on remote access" not in error["message"]
    assert "Widen" not in error["message"]
    assert settings_writes == []
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1
    assert ": raw_tcp_forward" in denied[0]
    assert "raw tcp forward from tailscale serve" in denied[0]
    assert [r for r in caplog.records if "ALLOWED" in r.getMessage()] == []


@pytest.mark.parametrize("relayed", sorted(RELAYED))
@pytest.mark.parametrize("scope", ["tailscale", "all"])
def test_with_no_serve_config_the_same_writes_keep_todays_answers(db, settings_writes, scope, relayed):  # noqa: F811
    _remote_access(db, True, scope)

    response = _client(("127.0.0.1", 50000), RELAYED[relayed]).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1


@pytest.mark.parametrize("scope", ["tailscale", "all"])
def test_a_direct_tailnet_peer_under_a_forward_keeps_its_scope_answer(
    db, settings_writes, tailscale_serve_config, scope  # noqa: F811
):
    from jacked.service import serve_forward

    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, scope)

    response = _client((TAILNET_IP, 50000), {}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1
    # Review L9: the allow means something only while the forward is seen.
    assert serve_forward.raw_tcp_forward_found() is True


def test_a_forward_to_this_machines_tailnet_address_refuses_a_client_at_that_address(
    db, settings_writes, caplog, tailscale_serve_config, monkeypatch  # noqa: F811
):
    """I1 (c): a raw forward to the bound tailnet address on the service port
    makes every relayed client look like that address, which scope tailscale
    allows. While it exists, a client at that address is refused."""
    import dataclasses

    from jacked.service import bind, serve_forward

    tailscale_serve_config(
        {"TCP": {"443": {"TCPForward": f"{OWN_TAILNET}:8321"}}}, local=serve_forward.plan_addresses
    )
    # The server bound loopback and its tailnet address (scope tailscale).
    plan = dataclasses.replace(
        bind._loopback_plan(8321), mode="tailscale", addresses=("127.0.0.1", OWN_TAILNET), tailscale_ip=OWN_TAILNET
    )
    monkeypatch.setattr(bind, "_active_plan", plan)
    _remote_access(db, True, "tailscale")
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    refused = _client((OWN_TAILNET, 50000), {}).put("/api/claude-settings/raw", json=HOOK)
    other = _client((TAILNET_IP, 50000), {}).put("/api/claude-settings/raw", json=HOOK)

    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "RAW_TCP_FORWARD"
    assert other.status_code == 200, other.text
    assert len(settings_writes) == 1
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1 and f"for client {OWN_TAILNET}: raw_tcp_forward" in denied[0]


@pytest.mark.parametrize("relayed", sorted(RELAYED))
def test_an_oauth_flow_under_a_forward_never_activates_whatever_the_scope(
    db, started_flows, tailscale_serve_config, relayed  # noqa: F811
):
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, "all")

    response = _client(("127.0.0.1", 50000), RELAYED[relayed]).post("/api/auth/accounts/add")

    assert response.status_code == 200, response.text
    assert started_flows[0].manual is True
    assert started_flows[0].allow_credential_activation is False


def test_the_remote_access_put_says_the_forward_to_a_relayed_request(db, tailscale_serve_config):  # noqa: F811
    from jacked.api.routes.settings_remote import _SETTINGS_LOCAL_ONLY_MESSAGE, _TCP_FORWARD_MESSAGE

    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, "all")
    body = {"enabled": False, "scope": "tailscale"}

    relayed = _client(("127.0.0.1", 50000), TAILNET_XFF).put("/api/settings/remote-access", json=body)
    direct = _client((TAILNET_IP, 50000), {}).put("/api/settings/remote-access", json=body)

    assert relayed.status_code == direct.status_code == 403
    assert relayed.json()["error"]["message"] == _TCP_FORWARD_MESSAGE
    # A direct tailnet browser is not on the host: the usual message is right.
    assert direct.json()["error"]["message"] == _SETTINGS_LOCAL_ONLY_MESSAGE
    assert db.get_setting("remote_access_enabled") == "true"


def test_the_status_says_when_the_answer_is_a_kept_one(db, tailscale_serve_config):  # noqa: F811
    answers = [RAW_TCP_FORWARDS["top level"], _cli_time_out]

    @with_status
    def run(args, timeout):
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if callable(answer):
            return answer(args, timeout)
        return subprocess.CompletedProcess(["tailscale", *args], 0, json.dumps(answer), "")

    probe = tailscale_serve_config(run)
    client = _client(*LOCAL)

    assert client.get("/api/settings/remote-access").json()["raw_tcp_forward_kept"] is False
    probe.refresh()
    status = client.get("/api/settings/remote-access").json()

    assert status["raw_tcp_forward_kept"] is True
    assert status["raw_tcp_forward_fix"]["kept"] is True
    assert status["raw_tcp_forward_fix"]["kept_reason"] == "the tailscale command did not answer in time"
