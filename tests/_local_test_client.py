"""The TestClient of every test connects as a browser on the host (127.0.0.1).

``tests/conftest.py`` imports this module before any test module loads, so
the patch applies to a client that a test module builds at import. Moved
from tests/conftest.py.
"""

import inspect

# Starlette's TestClient connects as the host NAME "testclient" by default.
# jacked.api.remote_access.request_is_local accepts only a loopback ADDRESS,
# so a test that passes no ``client`` connects as LOCAL_TEST_PEER, which is
# what a browser on the host sends. A test that passes ``client`` keeps it,
# so a test can still connect as a tailnet peer or as "testclient". This runs
# at import, before a test module builds a client at module level.
#
# Starlette also adds its own headers (user-agent, and the websocket upgrade
# headers) to the headers dict that a test passes, in place. A test that
# passes a shared table then changes it for every later test. The two
# wrappers below give Starlette a copy, so no test can change a shared dict.
# tests/unit/api/test_local_request.py pins it.
from starlette.testclient import TestClient as _TestClient  # noqa: E402

LOCAL_TEST_PEER = ("127.0.0.1", 50000)
# The index of each parameter in the signature, self included. The
# positional arguments after self reach a parameter only when there are
# at least that many.
_INIT_PARAMETERS = list(inspect.signature(_TestClient.__init__).parameters)
_CLIENT_POSITION = _INIT_PARAMETERS.index("client")
_HEADERS_POSITION = _INIT_PARAMETERS.index("headers")
_TESTCLIENT_INIT = _TestClient.__init__
_TESTCLIENT_WEBSOCKET_CONNECT = _TestClient.websocket_connect


def _testclient_init_as_local_peer(self, *args, **kwargs):
    if "client" not in kwargs and len(args) < _CLIENT_POSITION:
        kwargs["client"] = LOCAL_TEST_PEER
    if isinstance(kwargs.get("headers"), dict):
        kwargs["headers"] = dict(kwargs["headers"])
    elif len(args) >= _HEADERS_POSITION and isinstance(args[_HEADERS_POSITION - 1], dict):
        args = list(args)
        args[_HEADERS_POSITION - 1] = dict(args[_HEADERS_POSITION - 1])
    _TESTCLIENT_INIT(self, *args, **kwargs)


def _testclient_websocket_connect_with_a_copy(self, *args, **kwargs):
    if isinstance(kwargs.get("headers"), dict):
        kwargs["headers"] = dict(kwargs["headers"])
    return _TESTCLIENT_WEBSOCKET_CONNECT(self, *args, **kwargs)


_TestClient.__init__ = _testclient_init_as_local_peer
_TestClient.websocket_connect = _testclient_websocket_connect_with_a_copy
