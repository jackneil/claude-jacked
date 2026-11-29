"""Shared fixtures for every unit test (tests/unit and its subdirectories)."""

import os

import pytest


@pytest.fixture(scope="session", autouse=True)
def _testdiet_shape_root(tmp_path_factory):
    """The folder of the repository shapes of tests/_testdiet.py (``repo_shape``), for this session.

    Under xdist each worker has its own base folder in the base folder of
    the session, so the shapes go in that shared folder: each shape is built
    one time for the whole session. pytest removes the folder with its old
    base folders.
    """
    from tests import _testdiet

    base = tmp_path_factory.getbasetemp()
    root = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "testdiet-shapes"
    root.mkdir(exist_ok=True)
    _testdiet.SHAPE_ROOT = root


@pytest.fixture(autouse=True)
def _stop_signal_handlers_unchanged():
    """Fail a test that leaves a process-wide stop-signal handler changed.

    ``ServiceRunner.run`` routes the stop signals to its own runner while it
    runs and must put the previous handlers back when it returns (#138i).
    ``jacked upgrade`` turns SIGHUP and SIGTERM into its own interrupt for
    the length of the transaction and must also put them back. A handler
    left in place binds Ctrl+C (or a closed terminal) to a dead runner for
    every later test in this process, so Ctrl+C no longer raises
    KeyboardInterrupt.

    The fixture lives here, not in tests/unit/service, so it covers every
    unit test, including tests/unit/test_upgrade_command.py.

    The check uses the real ``signal`` functions captured before the test, so
    a test that patches ``signal.signal`` or ``signal.getsignal`` cannot hide
    a leak. A changed handler is put back before the failure is reported, so
    one leak fails one test and not every test after it.
    """
    import signal

    getsignal, setsignal = signal.getsignal, signal.signal
    names = ["SIGINT", "SIGTERM"]
    for optional in ("SIGHUP", "SIGBREAK"):  # POSIX only, Windows only
        if hasattr(signal, optional):
            names.append(optional)
    before = {name: getsignal(getattr(signal, name)) for name in names}

    yield

    changed = []
    for name, handler in before.items():
        if getsignal(getattr(signal, name)) is not handler:
            changed.append(name)
            setsignal(getattr(signal, name), handler)
    assert not changed, (
        f"the test left these stop-signal handlers changed: {changed}"
    )


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "live_tool: the test runs a real tool (pytest) and compares its output with a capture of "
                   "tests/fixtures/testdiet/captures; it runs in the default run")
