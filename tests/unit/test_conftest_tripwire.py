"""The real-process tripwire in tests/conftest.py must hold at every entry point.

On 2026-09-04 a test spawned a real detached tray and another drove the real
launchctl. Default arguments bound at import time (``run: Any = subprocess.run``)
would bypass a fixture-time patch, so the supervisor entry points resolve the
runner at call time and these tests pin both halves.
"""

from __future__ import annotations

import subprocess

import pytest


def test_run_refuses_supervisor_binaries():
    with pytest.raises(RuntimeError, match="real supervisor"):
        subprocess.run(["launchctl", "print", "gui/1"], capture_output=True)
    with pytest.raises(RuntimeError, match="real supervisor"):
        subprocess.run(["/bin/launchctl", "bootstrap", "gui/1", "x.plist"])


def test_popen_refuses_supervisor_binaries_and_service_lifecycle_commands():
    with pytest.raises(RuntimeError, match="real supervisor"):
        subprocess.Popen(["systemctl", "--user", "daemon-reload"])
    with pytest.raises(RuntimeError, match="real jacked service"):
        subprocess.Popen(["/x/bin/jacked", "service", "start", "--port", "8321"])


def test_run_refuses_every_service_lifecycle_verb():
    for verb in ("start", "restart", "preflight", "recover", "install"):
        with pytest.raises(RuntimeError, match="real jacked service"):
            subprocess.run(["/x/bin/jacked", "service", verb])


def test_check_output_routes_through_the_guard():
    with pytest.raises(RuntimeError, match="real supervisor"):
        subprocess.check_output(["schtasks.exe", "/Query"])


def test_supervisor_entry_points_do_not_capture_the_real_runner(tmp_path, monkeypatch):
    """A def-time default would bind the real subprocess.run before the fixture."""
    import inspect

    from jacked.service.supervisors import (
        install_owned_supervisor,
        restart_owned_supervisor,
        uninstall_owned_supervisor,
    )
    from jacked.service.supervisors.uninstall import (
        uninstall_owned_supervisor as uninstall_impl,
    )

    for function in (
        install_owned_supervisor,
        restart_owned_supervisor,
        uninstall_owned_supervisor,
        uninstall_impl,
    ):
        default = inspect.signature(function).parameters["run"].default
        assert default is None, function.__qualname__


def test_run_refuses_a_real_jacked_install():
    with pytest.raises(RuntimeError, match="real jacked install"):
        subprocess.run(["/x/bin/jacked", "install", "--force"])
    with pytest.raises(RuntimeError, match="real jacked install"):
        subprocess.Popen([r"C:\\x\\jacked.exe", "install"])


def _provider_sign_in_argvs():
    """Every argv jacked.web.external_login can launch for a sign-in: each
    provider's binary and login args, through cli_exec_argv, as find_bin can
    name the binary (shutil.which returns PATHEXT case on Windows: codex.EXE)."""
    from jacked.findbin import cli_exec_argv
    from jacked.web.external_login import _LOGIN_ARGS, _LOGIN_BINS

    for provider, args in _LOGIN_ARGS.items():
        binary = _LOGIN_BINS.get(provider, provider)
        yield cli_exec_argv(f"/usr/local/bin/{binary}", *args, is_win=False)
        for ext in (".exe", ".EXE", ".cmd", ".CMD", ".bat", ".BAT"):
            yield cli_exec_argv(rf"C:\Users\u\AppData\Roaming\npm\{binary}{ext}", *args, is_win=True)
    yield ["node", "/usr/lib/node_modules/@openai/codex/bin/codex.js", "login"]


@pytest.mark.parametrize("argv", list(_provider_sign_in_argvs()), ids=lambda a: " ".join(a)[-40:])
def test_run_refuses_a_real_provider_sign_in(argv):
    """The Codex Add and re-auth routes start `codex login --device-auth`,
    which talks to OpenAI and writes a real login; route tests fake
    start_provider_login, and this catches one that forgets to."""
    with pytest.raises(RuntimeError, match="real provider sign-in"):
        subprocess.Popen(argv)


def test_run_refuses_windows_style_supervisor_paths():
    with pytest.raises(RuntimeError, match="real supervisor"):
        subprocess.run([r"C:\\Windows\\System32\\schtasks.exe", "/Query"])


def test_run_refuses_supervisor_paths_containing_spaces():
    with pytest.raises(RuntimeError, match="real supervisor"):
        subprocess.run([r"C:\\Program Files\\Windows\\System32\\schtasks.exe", "/Query"])



def test_run_refuses_the_task_scheduler_com_query():
    """The Task Scheduler is read through PowerShell's COM API (#165i); a
    test must not reach the real one that way either."""
    from jacked.service.supervisors._task_xml import task_query_command

    with pytest.raises(RuntimeError, match="real supervisor"):
        subprocess.run(task_query_command("ai.hank.jacked"))


def test_run_allows_unrelated_powershell():
    """Only the COM task query is refused; other PowerShell stays usable.
    Off Windows the binary is missing, which is an OSError, not the guard."""
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", "exit 0"],
            capture_output=True, timeout=60, check=False,
        )
    except OSError:
        pass
