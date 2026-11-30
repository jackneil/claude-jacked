"""``jacked tests load``: where the test time of the agent sessions on this machine goes."""

from __future__ import annotations

from pathlib import Path

import click


@click.command(name="load")
@click.option("--since", default="2026-09-01", show_default=True, metavar="YYYY-MM-DD",
              help="Count the runs from this date.")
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
