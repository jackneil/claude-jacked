"""The dashboard Upgrade button when uv exits non-zero after the package landed (#426).

Seen on Windows: another session's ``jacked tests run`` held
``~/.local/bin/jacked.exe``. ``uv tool upgrade`` installed the new version
into the tool venv, then failed to copy that launcher (os error 32) and exited
1. The button stopped at the package step: no settings migration, no restart,
and the service kept serving the old version from memory. The old launcher is
a trampoline into the same venv, so the new version was already what runs.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

import jacked
import jacked.findbin
from jacked import upgrade_guard
from jacked.api import upgrade_steps
from jacked.api.routes import system
from jacked.api.upgrade_steps import UpgradeStepError


class _Registry:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    async def broadcast(self, event: str, payload: dict) -> None:
        self.events.append((event, payload))


@pytest.fixture
def steps(monkeypatch):
    """Stub every program the steps run; the uv step fails with exit 1."""
    commands: list[list[str]] = []

    async def _run(cmd):
        commands.append(cmd)
        if cmd[1:3] == ["tool", "upgrade"]:
            raise UpgradeStepError("The uv tool upgrade step failed with exit code 1.")

    def _stop_at_replace(prog, argv):
        raise OSError("process replacement stubbed out in a unit test")

    async def _no_sleep(_seconds):
        return None

    import jacked.service.restart as restart

    monkeypatch.setattr(jacked.findbin, "find_bin", lambda name, *a, **k: f"/stub/bin/{name}")
    monkeypatch.setattr(system, "find_bin", lambda name, *a, **k: f"/stub/bin/{name}")
    monkeypatch.setattr(system, "_upgrade_run_cmd", _run)
    monkeypatch.setattr(system.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(restart, "_exec_target", lambda: ("/stub/bin/jacked", ["jacked"]))
    monkeypatch.setattr(system.os, "execv", _stop_at_replace)
    return commands


def test_a_failed_uv_step_whose_package_landed_goes_on_to_migrate_and_restart(
    steps, monkeypatch, caplog
):
    monkeypatch.setattr(upgrade_steps, "package_landed", lambda: "0.118.0")
    registry = _Registry()

    with caplog.at_level(logging.WARNING, logger="jacked.api.upgrade_steps"):
        asyncio.run(system._run_upgrade_steps(registry))

    assert [cmd[1] for cmd in steps] == ["tool", "install"]
    events = [event for event, _ in registry.events]
    assert "upgrade_complete" in events
    # The replacement stub raises, so the run ends at the restart step, past the package step.
    assert registry.events[-1][1]["error"].startswith("Upgrade failed at the restart step")
    assert any("0.118.0" in r.getMessage() for r in caplog.records)


def test_a_failed_uv_step_that_installed_nothing_still_fails_at_the_package_step(
    steps, monkeypatch
):
    monkeypatch.setattr(upgrade_steps, "package_landed", lambda: None)
    registry = _Registry()

    asyncio.run(system._run_upgrade_steps(registry))

    assert [cmd[1] for cmd in steps] == ["tool"]
    assert registry.events[-1] == (
        "upgrade_failed",
        {"error": "The uv tool upgrade step failed with exit code 1."},
    )


@pytest.mark.parametrize(
    ("on_disk", "landed"),
    [("0.118.0", "0.118.0"), ("0.117.1", None), ("", None), ("0.117.0", None)],
)
def test_package_landed_names_only_a_newer_version_on_disk(monkeypatch, on_disk, landed):
    monkeypatch.setattr(jacked, "__version__", "0.117.1")
    monkeypatch.setattr(upgrade_guard, "installed_version", lambda: on_disk)

    assert upgrade_steps.package_landed() == landed
