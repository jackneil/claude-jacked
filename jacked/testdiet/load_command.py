"""``jacked tests load``: where the test time of the agent sessions on this machine goes."""

from __future__ import annotations

from pathlib import Path

import click

from jacked.testdiet.load import DEFAULT_DAYS  # standard library only: cheap at import


def _since_option(ctx, param, value):
    """Refuse a date that is not YYYY-MM-DD (usage error, exit 2): it would silently count no run."""
    from jacked.testdiet import load as _load

    if value is None:
        return _load.default_since()
    try:
        return _load.check_since(value)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc


@click.command(name="load")
@click.option("--since", default=None, callback=_since_option, metavar="YYYY-MM-DD",
              help=f"Count the runs from this date. Default: the last {DEFAULT_DAYS} days.")
@click.option("--projects", "projects", type=click.Path(file_okay=False, path_type=Path), default=None,
              help="The transcript folder. Default: ~/.claude/projects.")
@click.option("--longest", type=click.IntRange(min=0), default=0,
              help="Also list this many of the longest runs, with their commands (they can hold paths).")
def load_command(since, projects, longest):
    """Show where the test time of the agent sessions on this machine goes.

    It reads the Claude Code transcripts (the sessions and their subagents)
    and replays every test run: who ran it, full or targeted, how long, the
    time outside the runner's own clock, and how often runs overlapped.
    """
    from jacked.testdiet import load as _load

    root = projects or _load.default_projects_dir()
    if not root.is_dir():
        raise click.UsageError(f"no transcript folder at {root}")
    for line in _load.report_lines(_load.collect(root, since), longest):
        click.echo(line)
