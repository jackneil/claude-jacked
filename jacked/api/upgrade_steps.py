"""The subprocess steps of the dashboard upgrade (``POST /api/upgrade``).

``jacked.api.routes.system`` runs the steps and re-exports these names. They
live here so that the route module stays inside its line budget.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys

from jacked.public_errors import PublicError

logger = logging.getLogger(__name__)

SERVER_LOG_HINT = "See ~/.claude/jacked-server.log."

# A subcommand word that may name a step ("tool", "upgrade", "install").
_STEP_WORD = re.compile(r"[a-z][a-z-]{0,31}")


class UpgradeStepError(PublicError, RuntimeError):
    """An upgrade step failed. The message is fixed text written for the user.

    The ``upgrade_failed`` event sends the message to every dashboard client,
    remote ones too. So the message names the step and the exit code only.
    The installer's output goes to the host's log file (see
    :func:`_upgrade_run_cmd`), never into the message.
    """


class InstallerOutput(Exception):
    """The output of a failed installer, as an argument of a log record.

    The host's log file formats it in full. The dashboard log viewer names
    an exception argument by its type only (``jacked.api.log_capture``), so
    the output does not get to a client through the viewer either.
    """


def step_label(cmd: list[str]) -> str:
    """Name a step by its program and its first subcommand words.

    An argument that is not a plain word (an option, a path, code) is left out.

    >>> step_label(["/opt/bin/uv", "tool", "upgrade", "claude-jacked"])
    'uv tool upgrade'
    >>> step_label(["/opt/bin/jacked", "install", "--force"])
    'jacked install'
    >>> step_label(["/usr/bin/python3", "-c", "print('/Users/x')"])
    'python3'
    """
    words = [arg for arg in cmd[1:3] if _STEP_WORD.fullmatch(arg)]
    return " ".join([os.path.basename(cmd[0]), *words])


async def _upgrade_run_cmd(cmd: list[str]) -> None:
    """Run a subprocess command list, raising UpgradeStepError on failure or timeout.

    On cancellation (the service shutting down mid-upgrade) the child is
    terminated and awaited BEFORE the cancellation propagates, so the switch
    lease the caller holds is never released while an installer still runs.
    """
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
    except asyncio.TimeoutError:
        await _stop_child(proc)
        raise UpgradeStepError(f"The {step_label(cmd)} step timed out after 120 s. {SERVER_LOG_HINT}")
    except asyncio.CancelledError:
        await _stop_child(proc)
        raise
    if proc.returncode != 0:
        label = step_label(cmd)
        output = (stdout or b"").decode(errors="replace")
        logger.warning(
            "Upgrade step %s exited with code %s. Installer output:\n%s",
            label, proc.returncode, InstallerOutput(output or "(no output)"),
        )
        raise UpgradeStepError(
            f"The {label} step failed with exit code {proc.returncode}. {SERVER_LOG_HINT}"
        )


def package_landed() -> str | None:
    """The newer claude-jacked version on disk, or None when nothing newer landed.

    ``uv tool upgrade`` installs into the tool venv first and copies the
    launchers last. On Windows any running ``jacked.exe`` (another session's
    ``jacked tests run``, a hook) locks ``~/.local/bin/jacked.exe``, so uv
    exits 1 after the new version is already installed (#426). The old
    launcher is a trampoline into the same venv, so the new version is what
    runs. This asks the installed metadata, never uv's error text.
    """
    import importlib

    import jacked
    from jacked import upgrade_guard

    importlib.invalidate_caches()
    on_disk = upgrade_guard.installed_version()
    return on_disk if upgrade_guard.is_older(jacked.__version__, on_disk) else None


async def run_package_step(run_cmd, cmd: list[str]) -> None:
    """Run the package step through ``run_cmd``; go on when the package landed anyway.

    ``run_cmd`` is the caller's step runner, passed at call time so a test
    that replaces the runner on the route module still reaches this step.
    A failure that installed nothing still raises.
    """
    try:
        await run_cmd(cmd)
    except UpgradeStepError:
        landed = await asyncio.to_thread(package_landed)
        if not landed:
            raise
        logger.warning(
            "Upgrade step %s exited non-zero, but claude-jacked %s is installed; "
            "continuing. A running jacked.exe that locks the launcher is the usual cause.",
            step_label(cmd), landed,
        )


async def _stop_child(proc) -> None:
    """Terminate a child and wait for it, escalating to kill after 5 s.

    The cancelled ``communicate()`` no longer drains the child's stdout, and
    asyncio reports a child as finished only once its pipes close. A noisy
    child that ignores SIGTERM would fill the pipe and never be seen to
    exit, so a drain task reads the pipe to EOF while the child is stopped.
    """
    if proc.returncode is not None:
        return
    drain = asyncio.create_task(_drain(proc.stdout)) if proc.stdout is not None else None
    try:
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
    finally:
        if drain is not None:
            try:
                await asyncio.wait_for(drain, timeout=5)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001 - best effort
                drain.cancel()


async def _upgrade_broadcast(ws_registry, event: str, payload: dict) -> None:
    if ws_registry:
        try:
            await ws_registry.broadcast(event, payload)
        except Exception:
            logger.exception("Failed to broadcast %s", event)


def _spawn_mac_upgrade():
    """Run the installed CLI outside the launchd job being replaced."""
    from jacked.service.updater import UPDATE_LOG, _spawn_detached

    with UPDATE_LOG.open("a", encoding="utf-8") as log:
        return _spawn_detached(
            [sys.executable, "-I", "-m", "jacked", "upgrade"], log_fh=log
        )


async def hand_off_mac_upgrade(method: str, ws_registry) -> bool:
    """Let the CLI own preflight, migration, launchd handoff and rollback.

    The installer can shut down the serving tray. The dashboard's normal
    disconnect handler then polls for health. Sending upgrade_complete now
    would let the old server answer that poll before the install even starts.
    """
    from jacked.service.restart import get_restart_handler

    if sys.platform != "darwin" or method != "uv" or get_restart_handler() is None:
        return False
    await _upgrade_broadcast(ws_registry, "upgrade_progress", {
        "step": "upgrade", "message": "Updating jacked. The dashboard will reconnect automatically."
    })
    proc = await asyncio.to_thread(_spawn_mac_upgrade)
    # Keep the upgrade and switch leases while this server is alive. A
    # successful handoff cancels this task during shutdown. Never join the
    # child in an executor or terminate it here: it needs this process to exit.
    while (code := proc.poll()) is None:
        await asyncio.sleep(0.5)
    if code:
        raise UpgradeStepError(
            f"Jacked upgrade exited with code {code}. See ~/.claude/jacked-update.log."
        )
    await _upgrade_broadcast(ws_registry, "upgrade_noop", {
        "message": "The updater finished without restarting this dashboard. Check for updates again."
    })
    return True


async def _drain(stream) -> None:
    """Read a pipe to EOF, discarding the data."""
    while await stream.read(65536):
        pass
