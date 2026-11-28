"""Shared fixtures for service tests.

Every test in this directory gets ALL of the service modules' ~/.claude
writers redirected to a throwaway tmp dir automatically. Without this, any
test that drives updater.run_update / update_status / the tray (directly or
transitively) scribbles into the user's REAL ~/.claude files:

  - jacked-update.log         (fake PIDs like 12345, "method: editable", ...)
  - jacked-update-failed.txt  (bogus "update failed" recovery banner)
  - jacked-update-status.json (bogus "failed update" the tray surfaces)
  - jacked-service.pid / .log

A test run on a user machine then leaves junk diagnostics behind. Individual
tests may still monkeypatch their own path; this autouse default only covers
the ones that forget.
"""

import logging
import os

import pytest

# The test files that run the serve-forward probe (ruling R5-k of Task 7b fix
# round 5). In them, a check that raises fails the test: a probe that catches
# the error and logs it would let a test pass while the code under test fails.
_PROBE_TEST_FILES = frozenset({
    "test_serve_config.py",
    "test_serve_config_bind_fold.py",
    "test_serve_config_bind_lines.py",
    "test_serve_forward.py",
    "test_serve_forward_log.py",
    "test_serve_forward_no_cli.py",
    "test_serve_forward_state.py",
    "test_serve_forward_wiring.py",
    "test_serve_store.py",
    "test_tailscale_cli_fix.py",
    "test_tailscale_cli_trust.py",
    "test_tailscale_cli_trust_reasons.py",
    "test_tailscale_signs.py",
})
_FAILED_CHECK = "tailscale serve check failed"


@pytest.fixture
def allow_failed_check():
    """A probe test that makes a check step raise on purpose asks for this fixture."""


@pytest.fixture(autouse=True)
def _no_failed_probe_check(request):
    """Fail a probe test whose check raised (the probe logs a values-free WARNING)."""
    if request.node.path.name not in _PROBE_TEST_FILES or "allow_failed_check" in request.fixturenames:
        yield
        return
    failed = []

    class _Catch(logging.Handler):
        def emit(self, record):
            if _FAILED_CHECK in record.getMessage():
                failed.append(record.getMessage())

    handler = _Catch(logging.WARNING)
    # The parent of serve_forward and serve_lifespan, so each check of the probe is covered (ruling PR2-E).
    log = logging.getLogger("jacked.service")
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)
    if failed:
        pytest.fail(f"a tailscale serve check raised in a probe test: {failed}")


def isolate_windows_profile(monkeypatch, root):
    """Point APPDATA into ``root`` for the rest of the test.

    The legacy Startup script and the staged Windows task paths derive from
    APPDATA (``platform._get_windows_startup_path``,
    ``autostart._windows_vbs_path``, the Task Scheduler supervisor). On a
    real Windows host APPDATA names the user's roaming folder, where a
    legacy ``jacked.vbs`` can exist, and the inspector would then read it.
    The redirect applies on every platform, so no test result can depend on
    the APPDATA that the process inherited.
    """
    monkeypatch.setenv("APPDATA", str(root / "AppData" / "Roaming"))


@pytest.fixture(autouse=True)
def _isolate_claude_dir(tmp_path, monkeypatch):
    """Point every service-module ~/.claude path constant at a tmp dir.

    The modules freeze these paths from CLAUDE_DIR at import time, so we patch
    CLAUDE_DIR (for code that re-derives at call time) AND each frozen
    constant — including the `from jacked.service import PID_FILE` binding the
    tray captured at import. Module imports are guarded so a missing optional
    dep (e.g. pystray) can't break the whole service test suite.
    """
    if os.name == "nt":
        # GitHub's elevated Windows runner creates pytest temp directories with
        # BUILTIN\\Administrators as the owner. Production state creation
        # immediately hardens its directory; make the test root model that
        # same precondition before exercising fail-closed ownership checks.
        from jacked.service.windows_security import secure_windows_path

        secure_windows_path(tmp_path)

    fake = tmp_path / ".claude"
    fake.mkdir(parents=True, exist_ok=True)
    # Supervisor artifact paths derive from Path.home() (LaunchAgents, systemd
    # user units), not from CLAUDE_DIR. Point home at the tmp dir too so no
    # test can read or write the developer's real service definition.
    import pathlib

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: cls(tmp_path)))
    isolate_windows_profile(monkeypatch, tmp_path)
    if os.name == "nt":
        secure_windows_path(fake)

    # (module path, attribute, value) — set raising=False so a constant that
    # doesn't exist in a given module is silently skipped.
    targets = [
        ("jacked.service", "CLAUDE_DIR", fake),
        ("jacked.service", "PID_FILE", fake / "jacked-service.pid"),
        ("jacked.service", "SERVICE_LOG", fake / "jacked-service.log"),
        ("jacked.service.updater", "CLAUDE_DIR", fake),
        ("jacked.service.updater", "UPDATE_LOG", fake / "jacked-update.log"),
        ("jacked.service.updater", "RECOVERY_FILE", fake / "jacked-update-failed.txt"),
        ("jacked.service.update_status", "CLAUDE_DIR", fake),
        ("jacked.service.update_status", "UPDATE_STATUS_FILE", fake / "jacked-update-status.json"),
        # Tray captures PID_FILE via `from jacked.service import PID_FILE` at
        # import; patch that binding too so remove_pid()/write_pid() in tests
        # can't delete or overwrite the user's real PID file.
        ("jacked.service.tray", "PID_FILE", fake / "jacked-service.pid"),
        ("jacked.service.lifecycle", "CLAUDE_DIR", fake),
        ("jacked.service.platform", "CLAUDE_DIR", fake),
    ]

    import importlib

    for mod_name, attr, value in targets:
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue  # optional dep missing — nothing to patch in this module
        monkeypatch.setattr(mod, attr, value, raising=False)

    yield


@pytest.fixture
def absent_autostart():
    """Report "no autostart artifact" without asking the real supervisor.

    ``jacked service status`` always inspects autostart. On macOS the
    inspector reads the LaunchAgents plist first and answers ABSENT for the
    isolated tmp home without touching launchctl, so status tests passed
    there by accident. On Linux and Windows the inspector must ask
    ``systemctl --user is-enabled`` / ``schtasks /Query`` (a unit or task
    can be enabled with no staged file), which the ``_no_real_service_processes``
    tripwire refuses, failing every status test on those runners. Tests whose
    subject is the service state, not autostart, opt in here so the autostart
    axis is a fixed, platform-independent input.
    """
    from unittest.mock import patch

    from jacked.service.autostart import AutostartInspection, AutostartState

    with patch(
        "jacked.service.platform.inspect_autostart",
        return_value=AutostartInspection(AutostartState.ABSENT),
    ):
        yield


@pytest.fixture
def tray_module(monkeypatch):
    """Give ``jacked.service.tray``, with a fake pystray when pystray cannot load.

    pystray selects its GUI backend when it is imported. On a Linux runner
    with no display that import fails, so the tray module sets
    ``_TRAY_AVAILABLE = False`` and does not bind ``tray.pystray``. Then this
    fixture binds ``tray.pystray`` to ``tests.unit.service._fake_pystray``
    for the test, and the menu and runner tests run instead of skipping.
    When pystray loads, the fixture changes nothing, so the test uses the
    real pystray. The fake needs no Pillow.

    The fixture does not change ``_TRAY_AVAILABLE``. Only
    ``check_tray_deps`` reads it, and a test that runs the pystray tray must
    set it on purpose.
    """
    from jacked.service import tray

    if not tray._TRAY_AVAILABLE:
        from tests.unit.service import _fake_pystray

        monkeypatch.setattr(tray, "pystray", _fake_pystray, raising=False)
    return tray
