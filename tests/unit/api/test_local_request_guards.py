"""Static guards of the one local-request rule.

No authorization site compares a host to a list of names, and only the
named functions read a client address. Moved from test_local_request.py.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.unit.api.test_local_request import (
    PACKAGE,
)


# --- No authorization site compares a host to a list of names ---------------

LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "testclient"}

# (module, function) -> why the comparison is not a client authorization.
NOT_A_CLIENT_CHECK = {
    ("jacked/api/security.py", "host_header_allowed"): (
        "The Host header guard against DNS rebinding. It reads the Host header "
        "that the browser sent, not the client address."
    ),
    ("jacked/api/security.py", "host_is_loopback"): (
        "The Host header half of the one local rule (review V2 of PR-2): "
        "request_is_local calls it on the Host header that the browser sent, "
        "never on the client address."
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
    ("jacked/native_update/releases.py", "_is_loopback_host"): (
        "Checks outbound download URL hosts when test suites opt into allow_loopback=True; "
        "not an incoming client authorization check."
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
    ("jacked/api/mutation_gate.py", "not_direct"): (
        "Picks the copy of a refusal (review L12): a loopback client that is not "
        "local only because of a proxy or a Host name. Locality comes from "
        "why_not_local, and it never allows a request."
    ),
    ("jacked/api/security.py", "host_is_loopback"): (
        "Tests the Host header that the browser sent, not the client address: "
        "the Host half of why_not_local (review V2 of PR-2)."
    ),
    ("jacked/api/security.py", "listens_beyond_loopback"): (
        "Tests the bind addresses of this server, not a client, for the Host "
        "guard (review V2 of PR-2). It refuses more names, never fewer."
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
    ("jacked/native_update/releases.py", "_is_loopback_host"): (
        "Checks outbound download URL hosts when test suites opt into allow_loopback=True; "
        "not an incoming client authorization check."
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
