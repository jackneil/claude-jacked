"""Internal CLI entrypoints supporting native app launches and zero-lock handoff."""

from __future__ import annotations

import sys
from pathlib import Path

import click


def register_native_commands(main_group: click.Group) -> None:
    """Attach internal native helper subcommands to the root Click CLI."""

    @main_group.command(name="_app_launch", hidden=True)
    @click.option("--port", default=8321, type=int)
    def _app_launch(port: int) -> None:
        from jacked.native_update.app_launch import run_app_launch

        run_app_launch(port=port)

    @main_group.command(name="_native_finish_handoff", hidden=True)
    @click.option("--old-pid", required=True, type=int)
    @click.option("--port", default=8321, type=int)
    @click.option("--old-version", required=True)
    @click.option("--new-version", required=True)
    @click.option("--install-root", required=True)
    @click.option("--no-rollback", is_flag=True)
    def _native_finish_handoff(
        old_pid: int,
        port: int,
        old_version: str,
        new_version: str,
        install_root: str,
        no_rollback: bool,
    ) -> None:
        from jacked.native_update.app_launch import run_finish_handoff

        sys.exit(
            run_finish_handoff(
                old_pid=old_pid,
                port=port,
                old_version=old_version,
                new_version=new_version,
                install_root=Path(install_root),
                no_rollback=no_rollback,
            )
        )

    @main_group.command(name="_native_tray_update", hidden=True)
    @click.option("--parent-pid", required=True, type=int)
    @click.option("--target-version", default=None)
    @click.option("--port", default=8321, type=int)
    def _native_tray_update(
        parent_pid: int,
        target_version: str | None,
        port: int,
    ) -> None:
        from jacked.native_update.tray_ops import run_native_tray_update

        sys.exit(
            run_native_tray_update(
                parent_pid=parent_pid,
                target_version=target_version,
                port=port,
            )
        )
