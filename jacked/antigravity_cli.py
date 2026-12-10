"""CLI commands for Google Antigravity (`jacked antigravity` / `jacked agy`)."""

from __future__ import annotations

import json as _json
import sys

import click
from rich.console import Console
from rich.table import Table

from jacked.antigravity.accounts import (
    AntigravityAuthError,
    import_live_antigravity,
    live_antigravity_account_id,
    probe_agy_login_status,
    switch_to_antigravity_slot,
)
from jacked.antigravity.login_import import run_antigravity_login
from jacked.antigravity.plugins import (
    import_claude_plugins,
    list_antigravity_plugins,
    set_antigravity_plugin_enabled,
)
from jacked.antigravity.store import read_live_token_raw
from jacked.findbin import find_bin
from jacked.provider_cli import provider_db
from jacked.providers import ANTIGRAVITY, provider_of

_out = Console()


@click.group(name="antigravity")
def antigravity_group():
    """Manage Google Antigravity accounts, usage, and plugins (alias: agy)."""


@antigravity_group.command(name="add")
@click.option(
    "--login",
    "force_login",
    is_flag=True,
    help="Launch Google OAuth sign-in via `agy login` in an isolated home.",
)
def add_cmd(force_login: bool):
    """Import the live Antigravity login or sign in to add another Google account."""
    db = provider_db()
    try:
        try:
            if force_login or not read_live_token_raw():
                res = run_antigravity_login(db)
                acct = res["account"]
                _out.print(
                    f"[green][OK][/green] Added Antigravity account [bold]{acct['id']}[/bold] "
                    f"({res['email']})"
                )
            else:
                acct, is_new = import_live_antigravity(db)
                verb = "Imported" if is_new else "Refreshed"
                _out.print(
                    f"[green][OK][/green] {verb} live Antigravity account [bold]{acct['id']}[/bold] "
                    f"({acct['email']})"
                )
        except AntigravityAuthError as exc:
            _out.print(f"[red][FAIL][/red] {exc.public_message}")
            sys.exit(1)
    finally:
        db.close()


@antigravity_group.command(name="list")
@click.option("--json", "as_json", is_flag=True, help="Emit machine-readable JSON.")
def list_cmd(as_json: bool):
    """List Antigravity accounts tracked in jacked."""
    db = provider_db()
    try:
        accounts = [a for a in db.list_accounts() if provider_of(a) == ANTIGRAVITY]
        active_id = db.get_active_account_id(provider=ANTIGRAVITY)
        live_id = live_antigravity_account_id(db)
    finally:
        db.close()

    if as_json:
        rows = [
            {
                "id": a["id"],
                "email": a.get("email"),
                "active": a["id"] == active_id,
                "live": a["id"] == live_id,
                "usage_5h_pct": a.get("cached_usage_5h"),
                "usage_7d_pct": a.get("cached_usage_7d"),
            }
            for a in accounts
        ]
        click.echo(_json.dumps({"accounts": rows, "active_id": active_id, "live_id": live_id}))
        return

    if not accounts:
        _out.print("[dim]No Antigravity accounts stored. Run `jacked antigravity add`.[/dim]")
        return

    table = Table(title="Antigravity Accounts")
    table.add_column("ID", justify="right")
    table.add_column("Email")
    table.add_column("Active")
    table.add_column("5h %", justify="right")
    table.add_column("7d %", justify="right")
    for a in accounts:
        mark = "* live" if a["id"] == live_id else ("active" if a["id"] == active_id else "")
        u5 = f"{a['cached_usage_5h']:.0f}%" if a.get("cached_usage_5h") is not None else "-"
        u7 = f"{a['cached_usage_7d']:.0f}%" if a.get("cached_usage_7d") is not None else "-"
        table.add_row(str(a["id"]), str(a.get("email") or ""), mark, u5, u7)
    _out.print(table)


@antigravity_group.command(name="use")
@click.argument("account_id", type=int)
def use_cmd(account_id: int):
    """Switch the live Antigravity CLI credential to ACCOUNT_ID."""
    db = provider_db()
    try:
        try:
            acct = switch_to_antigravity_slot(db, account_id)
        except AntigravityAuthError as exc:
            _out.print(f"[red][FAIL][/red] {exc.public_message}")
            sys.exit(1)
    finally:
        db.close()
    _out.print(
        f"[green][OK][/green] Switched active Antigravity account to [bold]{account_id}[/bold] ({acct.get('email')})"
    )


@antigravity_group.command(name="status")
@click.option("--json", "as_json", is_flag=True, help="Emit machine-readable JSON.")
def status_cmd(as_json: bool):
    """Show Antigravity binary, live signed-in email, and PasserJack hook status."""
    agy_bin = find_bin("agy")
    live_email = probe_agy_login_status() if agy_bin else None
    plug_info = list_antigravity_plugins(include_cli=False)
    db = provider_db()
    try:
        active_id = db.get_active_account_id(provider=ANTIGRAVITY)
        live_id = live_antigravity_account_id(db)
    finally:
        db.close()

    payload = {
        "agy_bin": agy_bin,
        "live_email": live_email,
        "active_slot_id": active_id,
        "live_slot_id": live_id,
        "passerjack": plug_info.get("passerjack"),
    }
    if as_json:
        click.echo(_json.dumps(payload))
        return
    _out.print(f"agy binary: [cyan]{agy_bin or 'not found'}[/cyan]")
    _out.print(f"Live sign-in: [bold]{live_email or 'signed out'}[/bold] (slot={live_id})")
    pj = plug_info.get("passerjack") or {}
    if pj.get("hooks_present"):
        state = "enabled" if pj.get("hooks_enabled") else "disabled"
        _out.print(f"PasserJack hooks: {state} ({', '.join(pj.get('events') or pj.get('hooks_events') or [])})")


@antigravity_group.group(name="plugins")
def plugins_group():
    """Inspect, toggle, and import Antigravity plugins."""


@plugins_group.command(name="list")
@click.option("--json", "as_json", is_flag=True, help="Emit machine-readable JSON.")
def plugins_list_cmd(as_json: bool):
    """List installed Antigravity plugins and PasserJack hook status."""
    data = list_antigravity_plugins()
    if as_json:
        click.echo(_json.dumps(data))
        return
    plugins = data.get("plugins") or []
    if not plugins:
        _out.print("[dim]No Antigravity plugins found under ~/.gemini/config/plugins.[/dim]")
    else:
        for p in plugins:
            state = "[green]enabled[/green]" if p.get("enabled") else "[yellow]disabled[/yellow]"
            _out.print(f"- {p['id']} ({state}) {p.get('description') or ''}")
    pj = data.get("passerjack") or {}
    if pj.get("hooks_present"):
        _out.print(
            f"[green][OK][/green] PasserJack hooks present in ~/.gemini/config/hooks.json "
            f"(enabled={pj.get('hooks_enabled')})"
        )


@plugins_group.command(name="enable")
@click.argument("name")
def plugins_enable_cmd(name: str):
    """Enable an Antigravity plugin."""
    try:
        res = set_antigravity_plugin_enabled(name, True)
    except (ValueError, KeyError) as exc:
        _out.print(f"[red][FAIL][/red] {exc}")
        sys.exit(1)
    _out.print(f"[green][OK][/green] Enabled Antigravity plugin {res['id']} (via {res['via']})")


@plugins_group.command(name="disable")
@click.argument("name")
def plugins_disable_cmd(name: str):
    """Disable an Antigravity plugin."""
    try:
        res = set_antigravity_plugin_enabled(name, False)
    except (ValueError, KeyError) as exc:
        _out.print(f"[red][FAIL][/red] {exc}")
        sys.exit(1)
    _out.print(f"[yellow][-][/yellow] Disabled Antigravity plugin {res['id']} (via {res['via']})")


@plugins_group.command(name="import-claude")
@click.option("--dry-run", is_flag=True, help="Show the import command without running it.")
def plugins_import_claude_cmd(dry_run: bool):
    """Explicitly run `agy plugin import claude` to import compatible plugins."""
    res = import_claude_plugins(dry_run=dry_run)
    if not res.get("ok"):
        _out.print(f"[red][FAIL][/red] {res.get('error')}")
        sys.exit(1)
    if dry_run:
        _out.print(f"Dry run: {res.get('command')}")
        return
    _out.print("[green][OK][/green] Imported compatible Claude plugins into Antigravity")
    if res.get("output"):
        _out.print(res["output"])
