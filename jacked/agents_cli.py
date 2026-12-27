"""The ``jacked agents`` CLI group: turn the shipped agents on and off (#405i).

``jacked.cli`` adds this group with ``main.add_command``, so ``jacked/cli.py``
does not grow. The logic is in ``jacked.agent_catalog``. This module must not
import ``jacked.cli`` at load time, because ``jacked.cli`` imports it.
"""

from __future__ import annotations

import click
from rich.console import Console
from rich.markup import escape

from jacked import agent_catalog

console = Console()


@click.group(name="agents")
def agents_group():
    """Choose which jacked agents are installed."""


@agents_group.command(name="list")
def agents_list():
    """List the shipped agents and show which are on."""
    from rich.table import Table

    table = Table(title="Agents")
    for column in ("Agent", "Kind", "State", "Installed"):
        table.add_column(column, no_wrap=True)
    installed = {"jacked": "yes", "yours": "yes (your own copy)", "": "no"}
    for row in agent_catalog.rows(agent_catalog.jacked_home(), agent_catalog.DATA_ROOT):
        table.add_row(row["name"], "core" if row["core"] else "optional",
                      "on" if row["on"] else "off", installed[row["copy"]])
    console.print(table)
    console.print("Core agents are on by default. Turn an optional one on: jacked agents enable <name>")


@agents_group.command(name="enable")
@click.argument("name")
def agents_enable(name: str):
    """Install the agent NAME, and keep it on later installs."""
    _switch(name, True)


@agents_group.command(name="disable")
@click.argument("name")
def agents_disable(name: str):
    """Remove the agent NAME, and keep it off on later installs."""
    _switch(name, False)


def _switch(name: str, enabled: bool) -> None:
    names = agent_catalog.shipped_names(agent_catalog.DATA_ROOT)
    if name not in names:
        console.print(f"[red][FAIL][/red] Unknown agent '{escape(name)}'. Available: {', '.join(names)}")
        raise SystemExit(1)
    try:
        backup = agent_catalog.switch(agent_catalog.jacked_home(), agent_catalog.DATA_ROOT, name, enabled)
    except OSError as exc:
        console.print(f"[red][FAIL][/red] Could not change the {name} agent: "
                      f"{escape(agent_catalog.failure_reason(exc))}. Run the command again.", soft_wrap=True)
        raise SystemExit(1)
    console.print(f"[green][OK][/green] Agent {name} is {'on' if enabled else 'off'}. "
                  "Restart Claude Code to load the change.")
    warning = agent_catalog.core_warning(name, enabled)
    if warning:
        console.print(f"[yellow][!][/yellow] {warning}", soft_wrap=True)
    if backup is not None:
        console.print(f"[yellow][!][/yellow] Your own copy is now at {escape(str(backup))}", soft_wrap=True)
    from jacked.provider_install import detect_agents_skills_runtime

    if detect_agents_skills_runtime():
        console.print("Codex and Antigravity get this change on the next jacked install.")
