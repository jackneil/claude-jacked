"""``jacked tests cap on|off|status``: cap ``pytest -n auto`` in every Claude Code session on this machine.

pytest-xdist reads ``PYTEST_XDIST_AUTO_NUM_WORKERS`` for what ``-n auto``
and ``-n logical`` mean. Claude Code passes the ``env`` of
``~/.claude/settings.json`` to every shell command it runs (checked on
2026-11-30: a variable in settings ``env`` is visible in a Bash call), so one
value there caps every agent's parallel pytest run, wrapped by ``jacked tests
run`` or not. ``jacked tests run`` keeps a value that is already set.

It is off until the user turns it on. The default is half the performance
cores: two parallel runs then fill the machine, and a third waits its turn in
the scheduler instead of tripling the worker count.
"""

from __future__ import annotations

from pathlib import Path

import click

from jacked.testdiet.turn import WORKERS


def default_workers(cores: int) -> int:
    """Half the cores, at least 1.

    >>> default_workers(12), default_workers(1)
    (6, 1)
    """
    return max(1, cores // 2)


def set_cap(settings_path: Path, workers: int | None) -> bool:
    """Write the cap (``workers``) into settings ``env``, or remove it (None). Return True when the file changed."""
    from jacked.memory.settings_io import read_settings, write_settings

    settings = read_settings(settings_path)
    env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
    before = env.get(WORKERS)
    if workers is None:
        env.pop(WORKERS, None)
    else:
        env[WORKERS] = str(workers)
    if env.get(WORKERS) == before:
        return False
    if env:
        settings["env"] = env
    else:
        settings.pop("env", None)
    write_settings(settings_path, settings)
    return True


@click.command(name="cap")
@click.argument("state", type=click.Choice(["on", "off", "status"]))
@click.option("--workers", type=click.IntRange(min=1), default=None,
              help="The worker count of pytest -n auto. Default: half the performance cores.")
def cap_command(state, workers):
    """Cap pytest -n auto in every Claude Code session on this machine (on), remove the cap (off), or show it.

    It sets PYTEST_XDIST_AUTO_NUM_WORKERS in the env of ~/.claude/settings.json.
    New sessions pick it up; running sessions keep the env they started with.
    """
    from jacked.memory.settings_io import SettingsUnreadableError, read_settings, settings_path
    from jacked.testdiet.turn import performance_cores

    path = settings_path(Path.home())
    try:
        if state == "on":
            set_cap(path, workers or default_workers(performance_cores()))
        elif state == "off":
            set_cap(path, None)
        env = read_settings(path).get("env")
    except SettingsUnreadableError as exc:
        raise click.ClickException(f"{exc}; nothing was changed") from exc
    value = env.get(WORKERS) if isinstance(env, dict) else None
    click.echo(f"pytest -n auto is capped at {value} workers in new Claude Code sessions" if value
               else "pytest -n auto is not capped")
