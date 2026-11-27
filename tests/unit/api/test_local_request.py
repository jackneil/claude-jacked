"""Every authorization site asks one question: is this request local?

``jacked.api.remote_access.request_is_local`` answers it from the
connection: no forwarding header, and a client host that is a loopback IP
address. These tests walk each site through uvicorn's proxy step, the path of
the real server, with the same trusted proxy setting
(``jacked.api.serving.SERVER_SETTINGS``).

The sites and their probes:

- the app-wide write gate and its audit (``mutation_gate.mutation_decision``):
  here;
- the remote-access grant (``settings_remote._is_loopback_client``): here;
- the OAuth manual mode and activation (``auth._manual_oauth``): here;
- the account switch, its rate limit and its attribution (``auth.use_account``):
  ``tests/unit/test_use_account.py``;
- the debug routes (``routes.debug.require_loopback_client``):
  ``tests/unit/test_debug_routes_loopback.py``.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from jacked.api.main import app
from jacked.api.routes import auth as routes_auth
from jacked.api.serving import SERVER_SETTINGS
from jacked.web import oauth as oauth_mod
from jacked.web.database import Database

PACKAGE = Path(__file__).resolve().parents[3] / "jacked"
TAILNET_IP = "100.101.102.103"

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
    proxied = ProxyHeadersMiddleware(app, trusted_hosts=SERVER_SETTINGS["forwarded_allow_ips"])
    return TestClient(proxied, client=peer, headers=headers)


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
    ("jacked/api/remote_access.py", "request_is_local"): "The rule itself.",
    ("jacked/api/remote_access.py", "is_loopback_address"): (
        "The address test that request_is_local calls. Only request_is_local calls it."
    ),
    ("jacked/api/mutation_gate.py", "mutation_decision"): (
        "The host decides the scope and goes into the audit line. Locality "
        "comes from request_is_local."
    ),
    ("jacked/api/routes/debug.py", "require_loopback_client"): (
        "The host goes into the audit line, after request_is_local refused the request."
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
