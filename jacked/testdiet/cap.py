"""``jacked tests cap on|off|status``: cap ``pytest -n auto`` in every Claude Code session on this machine.

pytest-xdist reads ``PYTEST_XDIST_AUTO_NUM_WORKERS`` for what ``-n auto``
and ``-n logical`` mean. Claude Code passes the ``env`` of
``~/.claude/settings.json`` to every shell command it runs (checked on
2026-11-30: a variable in settings ``env`` is visible in a Bash call), so one
value there caps every agent's parallel pytest run, wrapped by ``jacked tests
run`` or not. ``jacked tests run`` lowers it further to a fair share while
other wrapped runs are active.

It is off until the user turns it on. The default is half the logical cores
(half the performance cores on Apple silicon): two parallel runs then fill
the machine, and a third waits its turn in the scheduler instead of tripling
the worker count. ``cap.json`` in the turn folder records the value jacked
wrote, so ``jacked uninstall`` removes only that value, never one the user set.
"""

from __future__ import annotations

import json
from pathlib import Path

import click

from jacked.testdiet.turn import WORKERS, turn_dir


def default_workers(cores: int) -> int:
    """Half the cores, at least 1.

    >>> default_workers(12), default_workers(1)
    (6, 1)
    """
    return max(1, cores // 2)


def _record_path() -> Path:
    return turn_dir() / "cap.json"


def _recorded() -> str | None:
    try:
        value = json.loads(_record_path().read_text(encoding="utf-8")).get("workers")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def _record(workers: int | None) -> None:
    path = _record_path()
    try:
        if workers is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"workers": str(workers)}), encoding="utf-8")
    except OSError:
        pass  # without the record, uninstall leaves the value in place: the safe side


def set_cap(settings_path: Path, workers: int | None) -> str | None:
    """Write the cap (``workers``) into settings ``env``, or remove it (None). Return the value it replaced."""
    from jacked.memory.settings_io import read_settings, write_settings

    settings = read_settings(settings_path)
    env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
    before = env.get(WORKERS)
    if workers is None:
        env.pop(WORKERS, None)
    else:
        env[WORKERS] = str(workers)
    if env.get(WORKERS) != before:
        if env:
            settings["env"] = env
        else:
            settings.pop("env", None)
        write_settings(settings_path, settings)
        _record(workers)
    elif workers is None:
        _record(None)
    return before  # a value the user set that equals the cap is not recorded: uninstall leaves it


def release_cap(settings_path: Path) -> bool:
    """Remove the cap that ``cap on`` wrote (``jacked uninstall``). A value the user set stays. True when removed."""
    from jacked.memory.settings_io import read_settings

    ours = _recorded()
    env = read_settings(settings_path).get("env")
    if ours is None or not isinstance(env, dict) or env.get(WORKERS) != ours:
        _record(None)
        return False
    set_cap(settings_path, None)
    return True


@click.command(name="cap")
@click.argument("state", type=click.Choice(["on", "off", "status"]))
@click.option("--workers", type=click.IntRange(min=1), default=None,
              help="The worker count of pytest -n auto. Default: half the logical cores (performance cores on "
                   "Apple silicon).")
def cap_command(state, workers):
    """Cap pytest -n auto in every Claude Code session on this machine (on), remove the cap (off), or show it.

    It sets PYTEST_XDIST_AUTO_NUM_WORKERS in the env of ~/.claude/settings.json.
    New sessions pick it up; running sessions keep the env they started with.
    """
    from jacked.memory.settings_io import SettingsUnreadableError, read_settings, settings_path
    from jacked.packs import jacked_home
    from jacked.testdiet.turn import performance_cores

    path = settings_path(jacked_home())
    try:
        before = None
        if state == "on":
            before = set_cap(path, workers or default_workers(performance_cores()))
        elif state == "off":
            set_cap(path, None)
        env = read_settings(path).get("env")
    except SettingsUnreadableError as exc:
        raise click.ClickException(f"{exc}; nothing was changed") from exc
    value = env.get(WORKERS) if isinstance(env, dict) else None
    if before and before != value:
        click.echo(f"it replaced the value {before} that was set before")
    click.echo(f"pytest -n auto is capped at {value} workers in new Claude Code sessions" if value
               else "pytest -n auto is not capped")
