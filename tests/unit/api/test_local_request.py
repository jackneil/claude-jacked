"""Every authorization site asks one question: is this request local?

``jacked.api.remote_access.request_is_local`` answers it from the
connection: no forwarding header, and a client host that is a loopback IP
address. These tests walk each site through the proxy-header step of the app
(``jacked.api.security.SocketPeerMiddleware``), the path of the real server,
with the same trusted proxy (``jacked.api.serving.PROXY_TRUSTED_HOSTS``).

The sites and their probes:

- the app-wide write gate and its audit (``mutation_gate.mutation_decision``):
  here;
- the remote-access grant (``settings_remote._is_loopback_client``): here;
- the OAuth manual mode and activation (``auth._manual_oauth``): here;
- the account switch, its rate limit and its attribution (``auth.use_account``):
  ``tests/unit/test_use_account.py``;
- the debug routes (``routes.debug.require_loopback_client``):
  ``tests/unit/test_debug_routes_loopback.py``.

A raw TCP forward of ``tailscale serve`` (``jacked.service.serve_forward``)
makes every request not local, at each site: here, and in the two files
above.
"""

from __future__ import annotations

import ast
import json
import logging
import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from jacked.api.main import app
from jacked.api.routes import auth as routes_auth
from jacked.web import oauth as oauth_mod
from jacked.web.database import Database

PACKAGE = Path(__file__).resolve().parents[3] / "jacked"
TAILNET_IP = "100.64.47.72"

# Each way a request that is not local can reach the service. All refused.
NOT_LOCAL = {
    "tailnet peer": ((TAILNET_IP, 50000), {}),
    "relayed 127.0.0.1": (("127.0.0.1", 50000), {"X-Forwarded-For": "127.0.0.1"}),
    "relayed ::1": (("127.0.0.1", 50000), {"X-Forwarded-For": "::1"}),
    "relayed localhost": (("127.0.0.1", 50000), {"X-Forwarded-For": "localhost"}),
    "relayed 127.0.0.2": (("127.0.0.1", 50000), {"X-Forwarded-For": "127.0.0.2"}),
    "Forwarded header": (("127.0.0.1", 50000), {"Forwarded": "for=127.0.0.1"}),
    # tailscale serve sets X-Forwarded-Host on every proxied request, and
    # X-Forwarded-For only when it has its serve context (serve.go,
    # addProxyForwardedHeaders). Either header alone is enough to refuse.
    "X-Forwarded-Host only": (("127.0.0.1", 50000), {"X-Forwarded-Host": "studio.tailnet-example.ts.net"}),
    "X-Forwarded-Proto only": (("127.0.0.1", 50000), {"X-Forwarded-Proto": "https"}),
}
LOCAL = (("127.0.0.1", 50000), {})


def _client(peer, headers) -> TestClient:
    """A client whose socket peer is ``peer``. The app runs the proxy-header step itself."""
    return TestClient(app, client=peer, headers=headers)


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "jacked.db"))
    sentinel = object()
    previous = getattr(app.state, "db", sentinel)
    app.state.db = database
    yield database
    if previous is sentinel:
        app.state._state.pop("db", None)
    else:
        app.state.db = previous
    database.close()


def _remote_access(db, enabled, scope="tailscale"):
    db.set_setting("remote_access_enabled", "true" if enabled else "false")
    db.set_setting("remote_access_scope", scope)


# --- The TestClient default (tests/conftest.py) --------------------------------


def test_a_test_client_with_no_client_connects_as_127_0_0_1():
    """tests/conftest.py: Starlette's default host is the name "testclient"."""
    seen = []

    async def _app(scope, receive, send):
        seen.append(scope["client"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    TestClient(_app).get("/")
    TestClient(_app, client=(TAILNET_IP, 7)).get("/")
    TestClient(_app, client=("testclient", 9)).get("/")

    assert [tuple(c) for c in seen] == [
        ("127.0.0.1", 50000),
        (TAILNET_IP, 7),
        ("testclient", 9),
    ]


def test_a_test_client_never_changes_the_headers_dict_that_it_gets():
    """tests/conftest.py: Starlette adds its own headers to the dict in place."""

    async def _app(scope, receive, send):
        if scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.close", "code": 1000})
            return
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    shared = {"X-A": "1"}
    client = TestClient(_app, headers=shared)
    client.get("/")
    with client.websocket_connect("/ws", headers=shared):
        pass
    positional = {"X-B": "2"}
    TestClient(_app, "http://testserver", True, "", "asyncio", None, None, positional)

    assert shared == {"X-A": "1"}
    assert positional == {"X-B": "2"}


# --- No authorization site compares a host to a list of names ---------------

LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "testclient"}

# (module, function) -> why the comparison is not a client authorization.
NOT_A_CLIENT_CHECK = {
    ("jacked/api/security.py", "host_header_allowed"): (
        "The Host header guard against DNS rebinding. It reads the Host header "
        "that the browser sent, not the client address."
    ),
    ("jacked/api/main.py", "lifespan"): (
        "The bind address of this server, for the warning that it is reachable "
        "from other machines."
    ),
    ("jacked/service/migrate.py", "map_host_to_setting"): (
        "Maps the --host value of the CLI to the remote access setting. It "
        "reads a bind address, not a client."
    ),
    ("jacked/service/bind.py", "describe_remote_exposure"): (
        "Finds the bind addresses of a bind plan that other machines can reach. "
        "It reads bind addresses, not a client."
    ),
}


def _names_in(node) -> set[str]:
    """The string constants of a literal tuple, list or set, or of a constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value.lower()}
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return {
            item.value.lower()
            for item in node.elts
            if isinstance(item, ast.Constant) and isinstance(item.value, str)
        }
    return set()


def _refers_to_a_loopback_list(node) -> bool:
    name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")
    return "LOOPBACK" in name.upper()


def _host_comparisons(path: Path) -> list[tuple[str, int]]:
    """``(function, line)`` of each comparison against a local name or list."""
    found = []

    def visit(node, function):
        for child in ast.iter_child_nodes(node):
            inner = (
                child.name
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                else function
            )
            if isinstance(child, ast.Compare):
                sides = [child.left, *child.comparators]
                if any(_names_in(side) & LOCAL_NAMES for side in sides) or any(
                    _refers_to_a_loopback_list(side) for side in child.comparators
                ):
                    found.append((inner, child.lineno))
            visit(child, inner)

    visit(ast.parse(path.read_text(encoding="utf-8")), "<module>")
    return found


def test_no_authorization_site_compares_a_host_to_a_name_list():
    offenders = []
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(PACKAGE.parent).as_posix()
        for function, line in _host_comparisons(path):
            if (relative, function) not in NOT_A_CLIENT_CHECK:
                offenders.append(f"{relative}:{line} in {function}")
    assert not offenders, (
        "decide locality with jacked.api.remote_access.request_is_local(conn): "
        + ", ".join(offenders)
    )


def test_the_guard_sees_each_form_of_a_host_comparison(tmp_path):
    sample = tmp_path / "sample.py"
    sample.write_text(
        "LOOPBACK_HOSTS = ('127.0.0.1',)\n"
        "def a(host):\n    return host in ('127.0.0.1', 'localhost')\n"
        "def b(host):\n    return host == 'testclient'\n"
        "def c(host):\n    return host not in LOOPBACK_HOSTS\n"
        "def d(host):\n    return host in {'::1'}\n"
        "def e(host):\n    return host in ('100.64.0.1',)\n",
        encoding="utf-8",
    )
    assert [name for name, _ in _host_comparisons(sample)] == ["a", "b", "c", "d"]


def test_no_module_holds_the_test_client_name_or_a_loopback_name_list():
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value == "testclient":
                pytest.fail(f"{path.name}:{node.lineno} names Starlette's test client host")
            if isinstance(node, ast.Name) and node.id == "LOOPBACK_HOSTS":
                pytest.fail(f"{path.name}:{node.lineno} uses LOOPBACK_HOSTS")


def test_each_exception_still_exists():
    """A stale exception would hide a new comparison in a renamed function."""
    for relative, function in NOT_A_CLIENT_CHECK:
        found = _host_comparisons(PACKAGE.parent / relative)
        assert function in {name for name, _ in found}, (relative, function)


# --- No authorization site reads the client address on its own ---------------

# (module, function) -> why it may read the client address or test loopback.
CLIENT_READERS = {
    ("jacked/api/remote_access.py", "why_not_local"): (
        "The rule itself. request_is_local is why_not_local(conn) is None."
    ),
    ("jacked/api/remote_access.py", "is_loopback_address"): (
        "The address test that why_not_local and came_through_this_machine call."
    ),
    ("jacked/api/remote_access.py", "came_through_this_machine"): (
        "Under a raw TCP forward, refuses a request that came in through this "
        "machine (a loopback client, a forwarding header or a relay address). "
        "It refuses more, never less: mutation_gate.raw_tcp_forward_relay."
    ),
    ("jacked/service/serve_config.py", "_reaches_this_machine"): (
        "Reads the target address of a raw TCP forward in the tailscale serve "
        "config, not a client. It finds a forward that makes tailnet clients "
        "look local, so it refuses more, never less."
    ),
    ("jacked/api/mutation_gate.py", "mutation_decision"): (
        "The host decides the scope and goes into the audit line. Locality "
        "comes from request_is_local."
    ),
    ("jacked/api/security.py", "_keep_socket_peer"): (
        "Keeps the socket peer in the scope before the proxy-header step, for the "
        "audit line only (R3-d). It decides nothing."
    ),
    ("jacked/api/mutation_gate.py", "audit_client"): (
        "The host goes into an audit line only, after the gate decided. Under a "
        "raw TCP forward with a forwarding header it is 'relayed' when the socket "
        "peer is this machine (L-F11, R3-d)."
    ),
}


def _client_reads(path: Path) -> list[tuple[str, int, str]]:
    """``(function, line, form)`` of each read of a client address or loopback test."""
    found = []

    def visit(node, function):
        for child in ast.iter_child_nodes(node):
            inner = (
                child.name
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                else function
            )
            form = None
            if isinstance(child, ast.Attribute) and child.attr == "client":
                # http.client is the standard library module, not a connection.
                if not (isinstance(child.value, ast.Name) and child.value.id == "http"):
                    form = ".client"
            elif isinstance(child, ast.Attribute) and child.attr == "is_loopback":
                form = ".is_loopback"
            elif isinstance(child, ast.Subscript) and _names_in(child.slice) == {"client"}:
                form = '["client"]'
            elif isinstance(child, ast.Call):
                callee = child.func
                name = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
                if name.lstrip("_") == "is_loopback_address":
                    form = "is_loopback_address()"
                elif name == "get" and child.args and _names_in(child.args[0]) == {"client"}:
                    form = '.get("client")'
            if form:
                found.append((inner, child.lineno, form))
            visit(child, inner)

    visit(ast.parse(path.read_text(encoding="utf-8")), "<module>")
    return found


def test_only_the_named_functions_read_a_client_address():
    """A site that decides on request.client.host, on is_loopback_address or
    on ip_address(...).is_loopback skips the forwarding-header rule. That is
    the class of defect that 183359c8 fixed: decide with request_is_local."""
    offenders = []
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(PACKAGE.parent).as_posix()
        for function, line, form in _client_reads(path):
            if (relative, function) not in CLIENT_READERS:
                offenders.append(f"{relative}:{line} {form} in {function}")
    assert not offenders, (
        "decide locality with jacked.api.remote_access.request_is_local(conn): "
        + ", ".join(offenders)
    )


def test_the_client_read_guard_sees_each_form(tmp_path):
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import ipaddress, http.client\n"
        "def a(request):\n    return is_loopback_address(request.client.host)\n"
        "def b(host):\n    return ipaddress.ip_address(host).is_loopback\n"
        "def c(scope):\n    return scope['client']\n"
        "def d(scope):\n    return scope.get('client')\n"
        "def e(conn):\n    return conn.client\n"
        "def f():\n    return http.client.HTTPConnection\n",
        encoding="utf-8",
    )
    assert sorted({name for name, _, _ in _client_reads(sample)}) == ["a", "b", "c", "d", "e"]


def test_each_client_reader_still_reads():
    """A stale entry would hide a new read in a renamed function."""
    for relative, function in CLIENT_READERS:
        found = _client_reads(PACKAGE.parent / relative)
        assert function in {name for name, _, _ in found}, (relative, function)


# --- The write gate and its audit (mutation_gate) ----------------------------

HOOK = {
    "content": {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "id"}]}]}},
    "confirm_overwrite": True,
}


@pytest.fixture
def settings_writes(monkeypatch):
    from jacked.api.routes import features

    calls = []
    monkeypatch.setattr(features, "_write_settings_json", lambda data: calls.append(data))
    return calls


@pytest.mark.parametrize("variant", sorted(NOT_LOCAL))
def test_the_write_gate_refuses_each_request_that_is_not_local(
    db, settings_writes, caplog, variant
):
    _remote_access(db, False)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*NOT_LOCAL[variant]).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "REMOTE_ACCESS_OFF"
    assert settings_writes == []
    # The audit treats it as remote, so the refusal is on the record. A
    # request that came through a proxy says so, with the header names only.
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1
    headers = NOT_LOCAL[variant][1]
    for name in headers:
        assert name.lower() in denied[0]
    if not headers:
        assert "forwarded" not in denied[0]


SERVE_ONLY = (("127.0.0.1", 50000), {"X-Forwarded-Host": "studio.tailnet-example.ts.net"})


def test_a_serve_only_write_is_outside_the_tailnet_scope(db, settings_writes, caplog):
    """Remote access on, scope tailscale: the request is remote, and its
    client 127.0.0.1 is not a tailnet address, so the answer is to widen the
    scope, and nothing is written."""
    _remote_access(db, True, "tailscale")
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*SERVE_ONLY).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "OUTSIDE_SCOPE"
    assert settings_writes == []
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1
    assert "for client 127.0.0.1: outside_scope" in denied[0]
    assert "forwarded: x-forwarded-host" in denied[0]


def test_a_serve_only_write_under_scope_all_is_allowed_as_remote(db, settings_writes, caplog):
    """Scope all allows every address, so the write goes through, and the
    audit records it as a remote action by 127.0.0.1."""
    _remote_access(db, True, "all")
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*SERVE_ONLY).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1
    allowed = [r.getMessage() for r in caplog.records if "ALLOWED" in r.getMessage()]
    assert allowed == [
        "Remote credential mutation ALLOWED (PUT /api/claude-settings/raw) for client "
        "127.0.0.1 (remote access on, scope=all)"
    ]


def test_the_write_gate_allows_a_plain_local_request(db, settings_writes, caplog):
    _remote_access(db, False)
    caplog.set_level(logging.INFO, logger="jacked.api.mutation_gate")

    response = _client(*LOCAL).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1
    assert not [r for r in caplog.records if "credential mutation" in r.getMessage()]


# --- The remote-access grant (settings_remote) -------------------------------


@pytest.mark.parametrize("variant", sorted(NOT_LOCAL))
def test_the_remote_access_grant_refuses_each_request_that_is_not_local(db, variant):
    # Remote access is on for the whole tailnet: the grant stays local only.
    _remote_access(db, True, "all")
    client = _client(*NOT_LOCAL[variant])

    assert client.get("/api/settings/remote-access").json()["editable"] is False
    response = client.put(
        "/api/settings/remote-access", json={"enabled": False, "scope": "tailscale"}
    )

    assert response.status_code == 403, response.text
    assert db.get_setting("remote_access_enabled") == "true"
    assert db.get_setting("remote_access_scope") == "all"


def test_the_remote_access_grant_allows_a_plain_local_request(db):
    _remote_access(db, True, "all")
    client = _client(*LOCAL)

    assert client.get("/api/settings/remote-access").json()["editable"] is True
    response = client.put(
        "/api/settings/remote-access", json={"enabled": False, "scope": "tailscale"}
    )

    assert response.status_code == 200, response.text
    assert db.get_setting("remote_access_enabled") == "false"


# --- OAuth manual mode and activation (auth._manual_oauth) -------------------


@pytest.fixture
def started_flows(monkeypatch):
    created = []

    class _StubFlow:
        def __init__(self, db, purpose="primary", target_account_id=None, manual=False,
                     allow_credential_activation=True):
            self.manual = manual
            self.allow_credential_activation = allow_credential_activation
            created.append(self)

        async def start(self):
            return {"flow_id": "stub", "auth_url": "https://example.invalid/", "mode": "manual" if self.manual else "browser"}

    monkeypatch.setattr(routes_auth, "OAuthFlow", _StubFlow)
    monkeypatch.setattr(oauth_mod, "OAuthFlow", _StubFlow)
    return created


@pytest.mark.parametrize("variant", sorted(NOT_LOCAL))
def test_an_oauth_flow_that_is_not_local_is_manual_with_no_activation(
    db, started_flows, variant
):
    _remote_access(db, False)

    response = _client(*NOT_LOCAL[variant]).post("/api/auth/accounts/add")

    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "manual"
    assert started_flows[0].manual is True
    assert started_flows[0].allow_credential_activation is False


def test_a_plain_local_oauth_flow_uses_the_browser_and_may_activate(db, started_flows):
    _remote_access(db, False)

    response = _client(*LOCAL).post("/api/auth/accounts/add")

    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "browser"
    assert started_flows[0].manual is False
    assert started_flows[0].allow_credential_activation is True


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


def _no_cli(args, timeout):
    raise FileNotFoundError(2, "No such file or directory", "tailscale")


def _cli_exit_one(args, timeout):
    return subprocess.CompletedProcess(["tailscale", *args], 1, "", "")


def _cli_time_out(args, timeout):
    raise subprocess.TimeoutExpired(["tailscale", *args], timeout)


def _cli_bad_json(args, timeout):
    return subprocess.CompletedProcess(["tailscale", *args], 0, "{not json", "")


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
    db, settings_writes, caplog, tailscale_serve_config, forward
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
def test_a_raw_tcp_forward_refuses_the_remote_access_grant(db, tailscale_serve_config, forward):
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
    db, started_flows, tailscale_serve_config, forward
):
    tailscale_serve_config(RAW_TCP_FORWARDS[forward])
    _remote_access(db, False)

    response = _client(*LOCAL).post("/api/auth/accounts/add")

    assert response.status_code == 200, response.text
    assert started_flows[0].manual is True
    assert started_flows[0].allow_credential_activation is False


def _assert_local_and_says_no_forward(db, settings_writes, client):
    response = client.put("/api/claude-settings/raw", json=HOOK)
    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1
    status = client.get("/api/settings/remote-access").json()
    assert status["editable"] is True
    assert status["raw_tcp_forward"] is False
    assert status["raw_tcp_forward_fix"] is None


@pytest.mark.parametrize("config", sorted(STILL_LOCAL))
def test_a_serve_config_with_no_raw_forward_to_this_port_keeps_local_local(
    db, settings_writes, tailscale_serve_config, config
):
    tailscale_serve_config(STILL_LOCAL[config])
    _remote_access(db, False)

    _assert_local_and_says_no_forward(db, settings_writes, _client(*LOCAL))


@pytest.mark.parametrize("answer", sorted(NO_RELAY))
def test_no_cli_or_no_tailscaled_keeps_local_local(db, settings_writes, tailscale_serve_config, answer):
    tailscale_serve_config(NO_RELAY[answer])
    _remote_access(db, False)

    _assert_local_and_says_no_forward(db, settings_writes, _client(*LOCAL))


@pytest.mark.parametrize("failure", sorted(NO_ANSWER))
def test_no_answer_from_the_cli_keeps_local_local(
    db, settings_writes, caplog, tailscale_serve_config, failure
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
    db, settings_writes, tailscale_serve_config
):
    """Fail closed at a site: the forward was seen, then the CLI times out."""
    answers = [RAW_TCP_FORWARDS["top level"], _cli_time_out]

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
    db, settings_writes, caplog, tailscale_serve_config, scope, relayed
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
def test_with_no_serve_config_the_same_writes_keep_todays_answers(db, settings_writes, scope, relayed):
    _remote_access(db, True, scope)

    response = _client(("127.0.0.1", 50000), RELAYED[relayed]).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1


@pytest.mark.parametrize("scope", ["tailscale", "all"])
def test_a_direct_tailnet_peer_under_a_forward_keeps_its_scope_answer(
    db, settings_writes, tailscale_serve_config, scope
):
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, scope)

    response = _client((TAILNET_IP, 50000), {}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 200, response.text
    assert len(settings_writes) == 1


def test_a_forward_to_this_machines_tailnet_address_refuses_a_client_at_that_address(
    db, settings_writes, caplog, tailscale_serve_config, monkeypatch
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
    db, started_flows, tailscale_serve_config, relayed
):
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, "all")

    response = _client(("127.0.0.1", 50000), RELAYED[relayed]).post("/api/auth/accounts/add")

    assert response.status_code == 200, response.text
    assert started_flows[0].manual is True
    assert started_flows[0].allow_credential_activation is False


def test_the_remote_access_put_says_the_forward_to_a_relayed_request(db, tailscale_serve_config):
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


def test_the_status_says_when_the_answer_is_a_kept_one(db, tailscale_serve_config):
    answers = [RAW_TCP_FORWARDS["top level"], _cli_time_out]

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


# --- Review M2: one copy for a raw_tcp_forward denial, at every route --------


def _denial_tables_and_lookups():
    tables, lookups = [], []
    for path in sorted(PACKAGE.rglob("*.py")):
        relative = path.relative_to(PACKAGE.parent).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
                keys = {key.id for key in node.value.keys if isinstance(key, ast.Name)}
                if "REASON_REMOTE_ACCESS_OFF" in keys:
                    tables.append((relative, node.lineno, keys))
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id.endswith("DENIED_MESSAGES")
            ):
                lookups.append(f"{relative}:{node.lineno}")
    return tables, lookups


def test_no_route_indexes_a_denial_table_directly():
    """A raw_tcp_forward denial has no entry in these tables: a direct
    lookup would raise. denied_response and denial_message add its copy."""
    tables, lookups = _denial_tables_and_lookups()

    assert len(tables) >= 6
    assert lookups == [], "use mutation_gate.denial_message(reason, table): " + ", ".join(lookups)
    for relative, line, keys in tables:
        assert {"REASON_REMOTE_ACCESS_OFF", "REASON_OUTSIDE_SCOPE"} <= keys, (relative, line)


def test_under_a_forward_by_name_a_client_at_any_address_of_this_machine_is_relayed(
    db, settings_writes, tailscale_serve_config, monkeypatch
):
    """Ruling V2: a name is not resolved, so jacked cannot list the address a
    relayed connection comes from. tailscaled dials from this machine, so a
    client at any address of this machine is relayed (a bind test)."""
    from jacked.service import serve_config

    lan = "192.0.2.44"
    tailscale_serve_config({"TCP": {"443": {"TCPForward": "studio.tailnet-example.ts.net:8321"}}})
    monkeypatch.setattr(serve_config, "is_own_address", lambda ip: ip == lan)
    _remote_access(db, True, "all")

    relayed = _client((lan, 50000), {}).put("/api/claude-settings/raw", json=HOOK)
    direct = _client((TAILNET_IP, 50000), {}).put("/api/claude-settings/raw", json=HOOK)

    assert relayed.status_code == 403, relayed.text
    assert relayed.json()["error"]["code"] == "RAW_TCP_FORWARD"
    assert direct.status_code == 200, direct.text
    assert len(settings_writes) == 1


# --- Fix round 2: the address test fails closed (S-F2, L-F9) and the fixture ---
# --- never reads the host's own interfaces (L-F8) --------------------------------


def test_the_serve_config_fixture_never_reads_the_host_interfaces(tailscale_serve_config, monkeypatch):
    """L-F8: under the fixture, the address test is a loopback-only fake,
    whatever addresses this host has. A socket that binds any address (a
    host whose own address is the example one) must not change the answer."""
    from jacked.service import serve_config, serve_forward

    tailscale_serve_config({})
    _patch_sockets(monkeypatch, _AnyAddressSocket)

    assert serve_forward.is_this_machine(TAILNET_IP) is False
    assert serve_forward.is_this_machine("127.0.0.1") is True
    assert serve_config.target_reach(f"{TAILNET_IP}:8321", serve_config.LocalAddresses(any_address=True)) is None


def _patch_sockets(monkeypatch, fake):
    """Replace the socket module that serve_config sees, never the process-wide one."""
    import socket
    from types import SimpleNamespace

    from jacked.service import serve_config

    names = ("AF_INET", "AF_INET6", "SOCK_STREAM", "SOCK_DGRAM")
    monkeypatch.setattr(serve_config, "socket", SimpleNamespace(socket=fake, **{n: getattr(socket, n) for n in names}))


class _AnyAddressSocket:
    def __init__(self, *args):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def bind(self, address):
        pass


def test_a_bind_error_under_a_forward_refuses_a_client_at_a_lan_address(
    db, settings_writes, tailscale_serve_config, monkeypatch
):
    """S-F2: the plan is on 0.0.0.0 and a forward names a host. A bind that
    fails with EADDRINUSE (the ephemeral ports are used up) does not prove
    that the client address is foreign, so the request is refused."""
    import errno

    from jacked.service import serve_config

    tailscale_serve_config({"TCP": {"443": {"TCPForward": "studio.tailnet-example.ts.net:8321"}}})
    monkeypatch.setattr(serve_config, "is_own_address", _REAL_IS_OWN_ADDRESS)

    class _BusySocket(_AnyAddressSocket):
        def bind(self, address):
            raise OSError(errno.EADDRINUSE, "Address already in use")

    _patch_sockets(monkeypatch, _BusySocket)
    _remote_access(db, True, "all")

    response = _client(("192.0.2.44", 50000), {}).put("/api/claude-settings/raw", json=HOOK)

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "RAW_TCP_FORWARD"
    assert settings_writes == []


def _real_is_own_address():
    from jacked.service import serve_config

    return serve_config.is_own_address


_REAL_IS_OWN_ADDRESS = _real_is_own_address()


# --- Fix round 2: the refusal copy is true in every state (L-F3), and the ------
# --- status says whether the viewer came through this machine (L-F6) ----------


def _switch_hint_for_a_forward() -> str:
    import re

    source = (PACKAGE / "data" / "web" / "js" / "components" / "account-switch-hint.js").read_text(encoding="utf-8")
    return re.search(r'raw_tcp_forward: "([^"]*)"', source).group(1)


def test_no_refusal_copy_offers_http_mode_as_an_alternative():
    """HTTP mode does not lift the lock: only removing the TCPForward does. The
    copy also must not say "sends raw TCP", which is false while tailscaled is down."""
    from jacked.api.remote_access import RAW_TCP_FORWARD_MESSAGE
    from jacked.api.routes.settings_remote import _TCP_FORWARD_MESSAGE

    for text in (RAW_TCP_FORWARD_MESSAGE, _TCP_FORWARD_MESSAGE, _switch_hint_for_a_forward()):
        assert "or use HTTP mode" not in text
        assert "Then, to keep remote access, use HTTP mode." in text
        assert "sends raw TCP" not in text
        assert "—" not in text


def test_the_status_says_whether_the_viewer_came_through_this_machine(db, tailscale_serve_config):
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    body = {"enabled": False, "scope": "tailscale"}

    relayed = _client(*LOCAL).get("/api/settings/remote-access").json()
    direct = _client((TAILNET_IP, 50000), {}).get("/api/settings/remote-access").json()
    refused = _client(*LOCAL).put("/api/settings/remote-access", json=body)

    assert relayed["raw_tcp_forward_relayed"] is True
    assert direct["raw_tcp_forward"] is True and direct["raw_tcp_forward_relayed"] is False
    assert refused.status_code == 403
    assert refused.json()["raw_tcp_forward_relayed"] is True


def test_with_no_forward_the_status_is_never_relayed(db):
    client = _client(*LOCAL)

    assert client.get("/api/settings/remote-access").json()["raw_tcp_forward_relayed"] is False
    saved = client.put("/api/settings/remote-access", json={"enabled": False, "scope": "tailscale"})
    assert saved.status_code == 200 and saved.json()["raw_tcp_forward_relayed"] is False


# --- L-F11: under a raw TCP forward, the audit line never names a value that -----
# --- the relayed client chose -------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "logger_name"),
    [("put", "/api/claude-settings/raw", "jacked.api.mutation_gate"), ("get", "/api/admin/debug/tasks", None)],
    ids=["write gate", "debug gate"],
)
def test_relayed_denials_with_chosen_forwarded_values_fold_into_one_line(
    db, settings_writes, caplog, tailscale_serve_config, method, path, logger_name
):
    tailscale_serve_config(RAW_TCP_FORWARDS["top level"])
    _remote_access(db, True, "all")
    caplog.set_level(logging.INFO)
    chosen = ["100.64.0.1", "100.64.0.2", "198.51.100.9"]

    for value in chosen:
        client = _client(("127.0.0.1", 50000), {"X-Forwarded-For": value})
        response = getattr(client, method)(path, **({"json": HOOK} if method == "put" else {}))
        assert response.status_code == 403, response.text

    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1, denied
    assert "for client relayed:" in denied[0]
    assert not any(value in denied[0] for value in chosen)
    assert settings_writes == []


def test_with_no_raw_forward_a_proxied_denial_still_names_its_client(db, caplog):
    """HTTP mode: tailscaled sets X-Forwarded-For itself, so the value stays."""
    _remote_access(db, False, "tailscale")
    caplog.set_level(logging.INFO)

    response = _client(("127.0.0.1", 50000), {"X-Forwarded-For": TAILNET_IP}).put(
        "/api/claude-settings/raw", json=HOOK
    )

    assert response.status_code == 403
    denied = [r.getMessage() for r in caplog.records if "DENIED" in r.getMessage()]
    assert len(denied) == 1 and f"for client {TAILNET_IP}:" in denied[0]
