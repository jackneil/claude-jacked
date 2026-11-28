"""The dashboard log viewer never carries raw exception text.

Every server log record goes to the in-memory log buffer, and the buffer goes
to every dashboard client: the ``server_logs_changed`` WebSocket event and
``GET /api/logs/server``. With remote access on, those clients can be on a
different machine, and neither surface has a login. The text of an exception
can name a home-directory path, a host, or a fragment of an HTTP response.

The rule under test: the viewer entry replaces each exception that a record
formats into its message with ``describe(exc)`` (the type and the errno
name). The host's log file formats the same record with the full text, so
local diagnosis keeps the detail.
"""

from __future__ import annotations

import asyncio
import errno
import io
import json
import logging

import httpx
import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from jacked.api.log_capture import ServerLogBuffer, _format_entry
from jacked.api.websocket import WebSocketRegistry

TOKEN = "sk-ant-oat01-SECRETTOKENFRAGMENT"
PATH = "/Users/someone/.claude/.credentials.json"


def _record(msg, args=(), level=logging.WARNING):
    return logging.LogRecord("jacked.test", level, __file__, 1, msg, args, None)


def _leaky() -> RuntimeError:
    return RuntimeError(f"401 body: {{'error': 'invalid_grant', 'token': '{TOKEN}'}}")


# ---------------------------------------------------------------------------
# The viewer entry
# ---------------------------------------------------------------------------


def test_exception_arg_is_described_not_formatted():
    entry = _format_entry(_record("Refresh failed for account %d: %s", (7, _leaky())))
    assert entry["msg"] == "Refresh failed for account 7: RuntimeError"
    assert TOKEN not in entry["msg"]


def test_os_error_arg_keeps_the_errno_name_only():
    exc = PermissionError(errno.EACCES, "Permission denied", PATH)
    entry = _format_entry(_record("Could not read %s", (exc,)))
    assert entry["msg"] == "Could not read PermissionError(EACCES)"


def test_repr_conversion_is_described_too():
    entry = _format_entry(_record("failed: %r", (_leaky(),)))
    assert entry["msg"] == "failed: RuntimeError"


def test_mapping_args_are_described():
    entry = _format_entry(_record("failed: %(err)s (n=%(n)d)", ({"err": _leaky(), "n": 3},)))
    assert entry["msg"] == "failed: RuntimeError (n=3)"


def test_exceptions_inside_a_list_arg_are_described():
    entry = _format_entry(_record("errors: %s", ([_leaky(), ValueError(PATH)],)))
    assert TOKEN not in entry["msg"]
    assert PATH not in entry["msg"]
    assert "RuntimeError" in entry["msg"] and "ValueError" in entry["msg"]


def test_exceptions_nested_in_mappings_and_sequences_are_described():
    nested = {"accounts": [{"id": 7, "error": _leaky()}, ({"path": ValueError(PATH)},)]}
    entry = _format_entry(_record("state: %s", (nested,)))
    assert TOKEN not in entry["msg"] and PATH not in entry["msg"]
    assert "RuntimeError" in entry["msg"] and "ValueError" in entry["msg"]


def test_containers_past_the_depth_limit_give_their_type_only():
    deep = [[[[[[_leaky()]]]]]]
    entry = _format_entry(_record("deep: %s", (deep,)))
    assert TOKEN not in entry["msg"]
    assert "<list>" in entry["msg"]


def test_a_set_holding_an_exception_and_a_nested_list_still_formats():
    entry = _format_entry(_record("set: %s", (frozenset({_leaky(), (1, ValueError(PATH))}),)))
    assert TOKEN not in entry["msg"] and PATH not in entry["msg"]


def test_a_non_string_message_holding_an_exception_is_described():
    entry = _format_entry(_record({"stage": "refresh", "error": _leaky()}))
    assert TOKEN not in entry["msg"]
    assert "RuntimeError" in entry["msg"]


def test_an_exception_as_the_message_is_described():
    entry = _format_entry(_record(_leaky()))
    assert entry["msg"] == "RuntimeError"


def test_a_message_that_does_not_format_shows_only_the_template():
    entry = _format_entry(_record("bad %d template", (_leaky(),)))
    assert TOKEN not in entry["msg"]
    assert entry["msg"].startswith("bad %d template")


def test_records_without_exceptions_are_unchanged():
    assert _format_entry(_record("val=%d name=%s", (42, "x")))["msg"] == "val=42 name=x"


# ---------------------------------------------------------------------------
# The two surfaces, and the host log file
# ---------------------------------------------------------------------------


class _FakeWebSocket:
    """A dashboard client on another machine, as the registry sees it."""

    def __init__(self):
        self.frames: list[str] = []

    async def send_text(self, text: str) -> None:
        self.frames.append(text)


def _logger_with(buf: ServerLogBuffer, stream: io.StringIO) -> logging.Logger:
    log = logging.getLogger("jacked.test.log_viewer_redaction")
    log.handlers.clear()
    log.propagate = False
    log.setLevel(logging.DEBUG)
    log.addHandler(buf.handler)
    file_like = logging.StreamHandler(stream)
    file_like.setFormatter(
        logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    )
    log.addHandler(file_like)
    return log


def test_websocket_client_gets_the_redacted_entry_and_the_file_keeps_detail():
    stream = io.StringIO()
    buf = ServerLogBuffer(maxlen=50)
    registry = WebSocketRegistry()
    remote = _FakeWebSocket()

    async def scenario():
        await registry.connect(remote, ["*"])
        buf.set_loop(asyncio.get_running_loop())
        buf.set_registry(registry)
        log = _logger_with(buf, stream)
        try:
            raise _leaky()
        except RuntimeError as exc:
            log.warning("Token refresh failed for account %s: %s", 7, exc)
        await asyncio.sleep(0.4)  # one flush window (FLUSH_INTERVAL_SEC = 0.15)
        buf.detach()

    asyncio.run(scenario())

    assert remote.frames, "the WebSocket client got no server_logs_changed event"
    event = json.loads(remote.frames[-1])
    assert event["type"] == "server_logs_changed"
    messages = [e["msg"] for e in event["payload"]["entries"]]
    assert messages == ["Token refresh failed for account 7: RuntimeError"]
    assert TOKEN not in remote.frames[-1]

    # The host log file keeps the full text for local diagnosis.
    assert TOKEN in stream.getvalue()


def test_remote_http_client_gets_the_redacted_entry():
    import jacked.api.routes.logs as logs_mod

    buf = ServerLogBuffer(maxlen=50)
    buf._handle_record(_record("Profile fetch failed: %s", (_leaky(),)))
    app = FastAPI()
    app.include_router(logs_mod.router, prefix="/api")
    original = logs_mod.server_log_buffer
    logs_mod.server_log_buffer = buf
    try:
        client = TestClient(app, client=("100.101.102.103", 51000))
        body = client.get("/api/logs/server").text
    finally:
        logs_mod.server_log_buffer = original
    assert TOKEN not in body
    assert "Profile fetch failed: RuntimeError" in body


def test_a_namedtuple_arg_does_not_break_the_entry():
    from collections import namedtuple

    Pair = namedtuple("Pair", "a b")
    entry = _format_entry(_record("pair %s", (Pair(_leaky(), 1),)))
    assert TOKEN not in entry["msg"]


# ---------------------------------------------------------------------------
# HTTP and OAuth failures: values-free in every log, the file included
# ---------------------------------------------------------------------------

BODY = json.dumps({"error": "invalid_grant", "error_description": f"code {TOKEN} expired"})


def test_http_failure_keeps_the_status_and_the_error_code_only():
    from jacked.public_errors import http_failure

    assert http_failure(400, BODY) == "HTTP 400 (error=invalid_grant)"
    assert http_failure(400, json.dumps({"error": f"bad {TOKEN}"})) == "HTTP 400"
    assert http_failure(500, f"<html>{TOKEN}</html>") == "HTTP 500"
    assert http_failure(500, "") == "HTTP 500"


def _flow(tmp_path):
    from jacked.web.database import Database
    from jacked.web.oauth import OAuthFlow

    flow = OAuthFlow(Database(str(tmp_path / "oauth.db")), purpose="primary")
    flow._state = "test-state"
    return flow


def _client_answering(status: int, text: str):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=text)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_token_exchange_failure_logs_no_body(tmp_path, caplog):
    flow = _flow(tmp_path)

    async def scenario():
        async with _client_answering(400, BODY) as client:
            await flow._exchange_code(client, "the-code")

    caplog.set_level(logging.DEBUG)
    try:
        asyncio.run(scenario())
    except httpx.HTTPStatusError:
        pass
    assert "Token exchange failed: HTTP 400 (error=invalid_grant)" in caplog.text
    assert TOKEN not in caplog.text


def test_api_key_creation_failure_logs_no_body(tmp_path, caplog):
    flow = _flow(tmp_path)

    async def scenario():
        async with _client_answering(403, BODY) as client:
            return await flow._create_api_key(client, "access", {})

    caplog.set_level(logging.DEBUG)
    asyncio.run(scenario())
    assert "API key creation failed: HTTP 403 (error=invalid_grant)" in caplog.text
    assert TOKEN not in caplog.text


def test_profile_and_usage_exceptions_log_the_type_only(tmp_path, caplog):
    flow = _flow(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused, token {TOKEN}")

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            assert await flow._fetch_profile(client, "access") == {}
            assert await flow._fetch_usage(client, "access") == {}

    caplog.set_level(logging.DEBUG)
    asyncio.run(scenario())
    assert "Profile fetch failed: ConnectError" in caplog.text
    assert "Usage fetch failed: ConnectError" in caplog.text
    assert TOKEN not in caplog.text


def test_codex_app_server_error_carries_the_code_only():
    from jacked.codex.usage import CodexUsageError, _read_result

    line = json.dumps({"id": 2, "error": {"code": -32603, "message": f"401 body {TOKEN}"}})

    class _Proc:
        def __init__(self):
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data((line + "\n").encode())
            self.stdout.feed_eof()

    async def scenario():
        return await _read_result(_Proc(), 2)

    with pytest.raises(CodexUsageError) as caught:
        asyncio.run(scenario())
    assert str(caught.value) == "codex app-server returned JSON-RPC error -32603"
    assert TOKEN not in str(caught.value)


# --- R5-f (F6, LOG-EXCEPTION-HOME-PATH): the home folder shows as "~" ------------
#
# Under a raw TCP forward of tailscale serve, a relayed tailnet device reads the
# log viewer as 127.0.0.1. Exception arguments are already described by type;
# a home path can still come in plain text (str(exc), a path argument).

HOME = "/home/owner"


def _home(monkeypatch, home=HOME):
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)


def _denied(home=HOME, sep="/"):
    return PermissionError(13, "Permission denied", sep.join([home, ".claude", "jacked-server.log"]))


def test_a_home_path_in_the_text_of_an_entry_shows_as_a_tilde(monkeypatch):
    _home(monkeypatch)

    entry = _format_entry(_record("File logging unavailable: %s", (str(_denied()),)))

    assert entry["msg"] == "File logging unavailable: [Errno 13] Permission denied: '~/.claude/jacked-server.log'"


def test_a_longer_folder_name_is_not_the_home_folder(monkeypatch):
    _home(monkeypatch)

    assert _format_entry(_record("in %s", (f"{HOME}x/data",)))["msg"] == f"in {HOME}x/data"


def test_the_windows_short_form_of_the_home_folder_shows_as_a_tilde(monkeypatch):
    """Review L7 of PR-2: with a long user name or one with a space, TEMP and
    some APIs give the 8.3 short form (C:\\Users\\JACKNE~1), which names the
    first characters of the user name."""
    from jacked.api import log_capture

    home, short = r"C:\Users\Jack Neil", r"C:\Users\JACKNE~1"
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.setattr(log_capture, "_short_path", lambda path: short if path == home else None, raising=False)
    log_capture._home_forms.cache_clear()
    try:
        entry = _format_entry(_record("open %s and %r", (r"C:\Users\JACKNE~1\AppData\Local\Temp\x.tmp", r"c:\users\jackne~1\y")))
    finally:
        log_capture._home_forms.cache_clear()

    assert entry["msg"] == r"open ~\AppData\Local\Temp\x.tmp and '~\\y'"


def test_the_short_form_lookup_is_none_off_windows():
    from jacked.api import log_capture

    if __import__("sys").platform == "win32":
        import pytest

        pytest.skip("the lookup reads the real file system on Windows")
    assert log_capture._short_path("/home/owner") is None


def test_a_windows_home_path_shows_as_a_tilde_in_any_case(monkeypatch):
    home = r"C:\Users\owner"
    monkeypatch.setenv("USERPROFILE", home)

    entry = _format_entry(_record("open %s", (r"c:\users\OWNER\.claude\x.log",)))

    assert entry["msg"] == r"open ~\.claude\x.log"


def test_the_logs_route_serves_no_home_path_to_any_viewer(monkeypatch):
    from jacked.api.log_capture import ServerLogBuffer
    from jacked.api.routes import logs

    _home(monkeypatch)
    buf = ServerLogBuffer()
    monkeypatch.setattr(logs, "server_log_buffer", buf)
    buf._handle_record(_record("File logging unavailable: %s", (str(_denied()),)))
    buf._handle_record(_record("File logging unavailable: %s", (_denied(),)))
    app = FastAPI()
    app.include_router(logs.router, prefix="/api")

    text = TestClient(app, client=("127.0.0.1", 50000)).get("/api/logs/server").text

    assert HOME not in text
    assert "~/.claude/jacked-server.log" in text and "PermissionError(EACCES)" in text


# --- PR2-C (R5F-WINDOWS-FORMS / R6-4): every text form of the home folder -------

_WIN_HOME = r"C:\Users\owner"


def _forms():
    from pathlib import PureWindowsPath

    return [
        pytest.param(HOME, "open /home/owner/x", "open ~/x", id="POSIX literal"),
        pytest.param(HOME, "HOME is /home/owner.", "HOME is ~.", id="POSIX then a period"),
        pytest.param(HOME, "a quote '/home/owner' and (/home/owner) and [/home/owner]", "a quote '~' and (~) and [~]",
                     id="POSIX then a quote or a closing bracket"),
        pytest.param(_WIN_HOME, r"open C:\Users\owner\x.log", r"open ~\x.log", id="Windows literal"),
        pytest.param(_WIN_HOME, str(PermissionError(13, "x", r"C:\Users\owner\a.log")), r"[Errno 13] x: '~\\a.log'",
                     id="Windows doubled (str of OSError)"),
        pytest.param(_WIN_HOME, repr(PureWindowsPath(r"C:\Users\owner\a")), "PureWindowsPath('~/a')",
                     id="Windows forward slash (pathlib)"),
        pytest.param(_WIN_HOME, r"open c:\users\OWNER\x and C:/USERS/owner/y", r"open ~\x and ~/y", id="Windows other case"),
        pytest.param(_WIN_HOME, r"open C:\Users\owner2\x and C:/Users/owner2/y", r"open C:\Users\owner2\x and C:/Users/owner2/y",
                     id="Windows longer name"),
        pytest.param(HOME, "open /home/owner2/x", "open /home/owner2/x", id="POSIX longer name"),
        pytest.param(HOME, "a=/home/owner, b:/home/owner; c>/home/owner| d=/home/owner:x e@/home/owner>",
                     "a=~, b:~; c>~| d=~:x e@~>", id="POSIX then other punctuation"),
        pytest.param(HOME, "keep /home/owner.bak/x and /home/owner-old", "keep /home/owner.bak/x and /home/owner-old",
                     id="POSIX longer name with a period or a hyphen"),
    ]


@pytest.mark.parametrize(("home", "text", "shown"), _forms())
def test_every_text_form_of_the_home_folder_shows_as_a_tilde(monkeypatch, home, text, shown):
    """The literal form, the doubled-backslash form of repr and OSError, and the
    forward-slash form of pathlib. A Windows home matches in any case. The match
    ends at a path boundary, so a longer folder name is not the home folder."""
    _home(monkeypatch, home)

    assert _format_entry(_record("%s", (text,)))["msg"] == shown
