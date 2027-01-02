"""Repo-root pytest configuration: isolation for doctests.

``tests/conftest.py`` applies only to items under ``tests/``. A doctest
collected from ``jacked/`` with ``--doctest-modules`` gets none of its
tripwires, so on 2026-10-26 the ``refresh_all_expiring_tokens`` doctest
opened the developer's real ``~/.claude/jacked.db`` and ran a migration on
it. This root conftest reaches every collected item, and its fixture gives
each doctest a throwaway home before the doctest runs.

The fixture is function-scoped and acts on doctest items only. A
session-scoped HOME move would also move HOME for every unit test, and the
per-test default-database isolation in ``tests/conftest.py`` would then
collapse into one database shared by the whole session.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

# The developer's real home, captured before any fixture can move HOME.
# pytest-xdist workers inherit a HOME that tests/conftest.py already moved,
# so the value goes to them in JACKED_TESTS_REAL_HOME (see tests/conftest.py).
REAL_HOME = Path(os.environ.setdefault("JACKED_TESTS_REAL_HOME", str(Path.home())))
if not (REAL_HOME.is_absolute() and REAL_HOME.is_dir()):
    # An empty, relative or wrong value would point every real-home tripwire
    # at the wrong folder and let the run pass: refuse to start instead.
    raise RuntimeError(
        f"JACKED_TESTS_REAL_HOME={str(REAL_HOME)!r} is not an existing absolute folder; "
        "unset it so the tests record the real home themselves"
    )

# No test can print or forward a real secret: remove each variable whose name
# looks like a secret before any test module loads (tests/secret_env.py). Its
# session fixture _no_secret_env does it again before the first test.
from tests.secret_env import scrub_secret_env  # noqa: E402

scrub_secret_env()

# Terminal-size variables that readline writes into the C environment.
_READLINE_SIZE_VARS = ("COLUMNS", "LINES")


def drop_readline_terminal_size(environ=os.environ, unsetenv=os.unsetenv) -> list[str]:
    """Remove the terminal size that readline put in the process environment.

    When the pytest process imports ``readline`` (libedit on macOS, GNU
    readline on Linux), readline calls ``setenv`` for ``COLUMNS`` and
    ``LINES``. ``os.environ`` does not see that call, but every child
    process inherits it, the pytest-xdist workers too. A worker then starts
    with ``COLUMNS=80`` and every module-level ``rich`` ``Console`` keeps a
    fixed width of 80. A test that sets ``COLUMNS`` itself then gets wrapped
    output that it does not get in a serial run (``test_usage_cmd``,
    ``test_claude_skill_preservation``). A value that ``os.environ`` holds
    (exported by the user, or set from Python) stays. Returns the names it
    removed from the C environment.

    >>> removed = []
    >>> drop_readline_terminal_size({"LINES": "40"}, removed.append)
    ['COLUMNS']
    >>> removed
    ['COLUMNS']
    """
    dropped = [name for name in _READLINE_SIZE_VARS if name not in environ]
    for name in dropped:
        unsetenv(name)
    return dropped


drop_readline_terminal_size()


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    # Again just before pytest-xdist starts its workers (its own
    # pytest_sessionstart runs last), in case readline loaded after import.
    drop_readline_terminal_size()


def _is_doctest(node) -> bool:
    from _pytest.doctest import DoctestItem

    return isinstance(node, DoctestItem)


@pytest.fixture(autouse=True)
def _isolate_doctest_home(request, tmp_path_factory, monkeypatch):
    """Give every doctest a temporary HOME, database, and blocked Keychain.

    - HOME and USERPROFILE point at a new temporary directory, so
      ``~/.claude/jacked.db`` and ``~/.claude/.credentials.json`` resolve
      there.
    - ``jacked.web.database._default_db_path`` resolves inside that home.
    - The real ``security`` tool (the macOS Keychain) raises instead of
      running.
    - A request to a real Anthropic host raises instead of leaving the
      machine.
    """
    if not _is_doctest(request.node):
        yield
        return

    home = tmp_path_factory.mktemp("doctest-home")
    (home / ".claude").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    from jacked.web import database

    monkeypatch.setattr(
        database, "_default_db_path", lambda: str(home / ".claude" / "jacked.db")
    )

    import subprocess

    from jacked.credentials import macos_store

    backend = macos_store.SecurityCliBackend
    real_invoke = backend._invoke

    def guarded_invoke(self, args, *, is_interactive, stdin=None):
        if self._run is subprocess.run and self._tool == macos_store.SECURITY_TOOL:
            raise RuntimeError("doctest tripwire: real Keychain access via security")
        return real_invoke(self, args, is_interactive=is_interactive, stdin=stdin)

    monkeypatch.setattr(backend, "_invoke", guarded_invoke)

    import httpx

    real_get = httpx.get
    real_async_send = httpx.AsyncClient.send
    real_send = httpx.Client.send

    def _guard(url) -> None:
        host = httpx.URL(str(url)).host or ""
        if host.endswith(("anthropic.com", "claude.ai", "claude.com")):
            raise RuntimeError(f"doctest tripwire: real request to {host}")

    def guarded_get(url, *args, **kwargs):
        _guard(url)
        return real_get(url, *args, **kwargs)

    async def guarded_async_send(self, req, *args, **kwargs):
        _guard(req.url)
        return await real_async_send(self, req, *args, **kwargs)

    def guarded_send(self, req, *args, **kwargs):
        _guard(req.url)
        return real_send(self, req, *args, **kwargs)

    monkeypatch.setattr(httpx, "get", guarded_get)
    monkeypatch.setattr(httpx.AsyncClient, "send", guarded_async_send)
    monkeypatch.setattr(httpx.Client, "send", guarded_send)

    # No doctest changes the lid close action of the real computer (the
    # tests/-only tripwire does not reach doctest items).
    from jacked.service import keep_awake_lid

    def _refuse_lid(self, *args):
        pytest.fail("doctest tripwire: a write to the real lid close action")

    monkeypatch.setattr(keep_awake_lid.WindowsLid, "write", _refuse_lid)
    monkeypatch.setattr(keep_awake_lid.WindowsLid, "apply", _refuse_lid)

    # No doctest starts a service, drives a supervisor, or runs a jacked
    # install (the tests/-only tripwire does not reach doctest items).
    real_popen = subprocess.Popen
    real_run = subprocess.run
    supervisors = ("launchctl", "systemctl", "schtasks", "schtasks.exe", "security")

    def _refuse(args) -> None:
        text = " ".join(str(a) for a in args) if isinstance(args, (list, tuple)) else str(args)
        head = str(args[0]) if isinstance(args, (list, tuple)) and args else text.split(" ", 1)[0]
        first = head.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if first in supervisors:
            raise RuntimeError("doctest tripwire: real supervisor/keychain call: " + first)
        if "jacked" in text and re.search(r"\b(service|install)\b", text):
            raise RuntimeError("doctest tripwire: real jacked lifecycle command")

    class _GuardedPopen(real_popen):
        def __init__(self, args, *popen_args, **popen_kwargs):
            _refuse(args)
            super().__init__(args, *popen_args, **popen_kwargs)

    def _guarded_run(args, *run_args, **run_kwargs):
        _refuse(args)
        return real_run(args, *run_args, **run_kwargs)

    monkeypatch.setattr(subprocess, "Popen", _GuardedPopen)
    monkeypatch.setattr(subprocess, "run", _guarded_run)

    # No doctest reads or stops the developer's real Codex daemon: the daemon
    # code runs only the Codex that a doctest hands it. The twin of
    # _no_real_codex_daemon in tests/conftest.py.
    import jacked.codex.daemon as codex_daemon

    real_codex_command = codex_daemon._codex_command
    monkeypatch.setattr(
        codex_daemon,
        "_codex_command",
        lambda base, env, codex_bin: real_codex_command(base, env, codex_bin) if codex_bin else (None, {}),
    )

    from jacked.native_update import releases as native_releases

    monkeypatch.setattr(native_releases, "get_latest_github_release", lambda *a, **kw: None)
    yield
