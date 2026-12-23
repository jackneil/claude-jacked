"""``jacked webux --hosted``: the dashboard as the child process of another app.

A desktop app can run the accounts and usage dashboard on a machine where
``jacked install`` never ran. It starts this process, reads one JSON line from
stdout, and keeps the stdin pipe open for as long as it wants the server. The
contract with that app:

- The server binds 127.0.0.1 only, whatever the Remote access setting says.
- One jacked service runs per user: this process takes the lease that the tray
  takes, so two servers never refresh the same tokens. A busy lease prints the
  ``busy`` line and exits with ``EXIT_BUSY``. Every other failure exits 1.
- It publishes no instance manifest and starts no tray. An owner record beside
  the lease names it, so the tray and the ``jacked service`` commands can say
  who holds the service (``hosted_owner_notice``).
- When stdin reaches its end, the parent is gone, and the server stops.
- ``is_hosted`` is true in this process only. ``GET /api/version`` reports it,
  and ``jacked.api.write_gate`` refuses every write that the accounts and usage
  pages do not need.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Callable, NoReturn, Optional, TextIO

import click

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import Response

    from jacked.service.instance import ServicePaths

logger = logging.getLogger(__name__)

EXIT_BUSY = 3
LOOPBACK = "127.0.0.1"
MAX_PORT = 65535
# How long a stopping server may take before the process ends without it.
STOP_GRACE_SECONDS = 10.0
# User-facing: the 409 of a route that a hosted service refuses. No em-dash.
HOSTED_REFUSAL = (
    "jacked runs inside another app here. That app updates and restarts it, "
    "so this is not available from the dashboard."
)

# Set by run_hosted only. Not an environment variable: every child process
# inherits one, and a stray one would make a normal tray refuse its upgrades.
_hosted = False


def is_hosted() -> bool:
    """Whether this process runs ``jacked webux --hosted``."""
    return _hosted


def refuse_when_hosted() -> None:
    """A route dependency: 409 for an action that the parent app owns."""
    from fastapi import HTTPException

    if is_hosted():
        raise HTTPException(409, HOSTED_REFUSAL, headers={"Cache-Control": "no-store"})


def hosted_page(index: Path) -> Response:
    """``index.html`` with ``data-hosted="1"`` on its root element.

    app.js reads the mark at load, so the page never draws the links that a
    hosted dashboard hides while it waits for ``/api/version``.
    """
    from fastapi.responses import HTMLResponse

    page = index.read_bytes().replace(b"<html ", b'<html data-hosted="1" ', 1)
    return HTMLResponse(page, headers={"Cache-Control": "no-cache, must-revalidate"})


def busy_line(port: Optional[int]) -> str:
    """The stdout line when another jacked service holds the lease.

    >>> busy_line(8321)
    '{"jacked_hosted": "busy", "port": 8321}'
    >>> busy_line(None)
    '{"jacked_hosted": "busy", "port": null}'
    """
    return json.dumps({"jacked_hosted": "busy", "port": port})


def starting_line(port: int, version: str) -> str:
    """The stdout line just before the server starts.

    >>> starting_line(8399, "1.2.3")
    '{"jacked_hosted": "starting", "port": 8399, "version": "1.2.3"}'
    """
    return json.dumps({"jacked_hosted": "starting", "port": port, "version": version})


# --- Who holds the service ---


def _owner_record(paths: ServicePaths) -> Path:
    return paths.lease.with_name("api-v2.hosted.json")


def _write_owner(paths: ServicePaths, port: int) -> None:
    """Name this process as the owner. A failure costs the name, not the service."""
    from jacked.service.instance_storage import current_process_identity, publish_private_json

    try:
        process = current_process_identity()
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        publish_private_json(
            _owner_record(paths), {**vars(process), "port": port, "started_at": started}
        )
    except Exception as exc:  # noqa: BLE001 - the record is a convenience
        logger.warning("Could not write the hosted owner record: %s", type(exc).__name__)


def _remove_owner(paths: ServicePaths) -> None:
    try:
        _owner_record(paths).unlink(missing_ok=True)
    except OSError as exc:
        # A record that stays names a dead process, and a reader ignores it.
        logger.warning("Could not remove the hosted owner record: %s", type(exc).__name__)


def _live_owner(paths: ServicePaths) -> Optional[tuple[int, int]]:
    """``(port, pid)`` of the live hosted service, or None.

    A killed process leaves its record behind, so the record counts only while
    the exact process that it names still runs.
    """
    from jacked.service.instance_models import BindIdentity, ProcessIdentity
    from jacked.service.instance_storage import process_is_stale, read_private_json

    try:
        record = read_private_json(_owner_record(paths))
        port = BindIdentity(LOOPBACK, record["port"]).port
        process = ProcessIdentity(record["pid"], record["creation_id"], record["executable"])
        if not isinstance(process.pid, int) or process_is_stale(process):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return port, process.pid


def hosted_owner_notice(paths: Optional[ServicePaths] = None) -> Optional[str]:
    """One sentence for the user when another app hosts jacked now, else None."""
    from jacked.service.lifecycle import default_service_paths

    owner = _live_owner(paths or default_service_paths())
    if owner is None:
        return None
    port, pid = owner
    return (
        f"jacked is running inside another app on port {port} (pid {pid}). "
        "Quit that app to use the jacked service."
    )


def exit_if_app_hosts_jacked() -> None:
    """End a service command with exit 1 while another app hosts jacked."""
    if notice := hosted_owner_notice():
        click.echo(notice)
        sys.exit(1)


def owner_port(paths: ServicePaths) -> Optional[int]:
    """The port of the live service that holds the lease, or None when unknown.

    A hosted service has its owner record. For a tray, discovery answers the
    usual port with source ``default`` when it has no evidence, and a manifest
    can outlive a tray that crashed. Neither of those names the owner.
    """
    from jacked.service.instance import manifest_is_proven_stale
    from jacked.service.lifecycle import discover_service

    if owner := _live_owner(paths):
        return owner[0]
    found = discover_service(paths)
    if found.source == "legacy":
        return found.port
    if found.source != "manifest":
        return None
    try:
        return None if manifest_is_proven_stale(paths.manifest) else found.port
    except (OSError, ValueError):
        return None


# --- The parent app ---


def take_parent_pipe(stream: Optional[TextIO]) -> Optional[int]:
    """Move the parent's stdin pipe to a private descriptor and return it.

    None when there is no parent to watch: no stdin, a stand-in stream with no
    descriptor (``jacked.headless``), or a terminal.

    The descriptor of ``stream`` then reads the null device. On Windows a child
    process that inherits a pipe on which this process waits in a read hangs
    before its first instruction, and the service starts many children (the
    provider CLIs, git, tailscale). ``os.dup`` makes a descriptor that no child
    inherits.
    """
    try:
        if stream is None or stream.isatty():
            return None
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return None
    private = os.dup(fd)
    null = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(null, fd)
    finally:
        os.close(null)
    if sys.platform == "win32" and fd == 0:
        _point_windows_stdin_at(fd)
    return private


def _point_windows_stdin_at(fd: int) -> None:
    """Make the process standard-input handle the handle of ``fd``.

    ``os.dup2`` does this in a console program only. In a windowed one the old
    handle is closed but stays registered, and each later spawn fails with
    "The handle is invalid".
    """
    import ctypes
    import msvcrt

    set_std_handle = ctypes.WinDLL("kernel32").SetStdHandle
    set_std_handle.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    std_input_handle = 0xFFFFFFF6  # (DWORD)-10
    set_std_handle(std_input_handle, msvcrt.get_osfhandle(fd))


def stop_with_parent(
    fd: int,
    server,
    *,
    grace: float = STOP_GRACE_SECONDS,
    exit_now: Callable[[int], object] = os._exit,
) -> None:
    """Wait until the parent closes the pipe ``fd``, then stop ``server``.

    ``os.read``, not ``sys.stdin``: a daemon thread that waits inside the
    buffered stdin object makes the interpreter abort at exit. A process that
    still runs ``grace`` seconds later is ended with ``exit_now``.
    """
    try:
        while os.read(fd, 4096):
            pass
    except OSError:
        logger.warning("The pipe from the parent app failed; counting the parent as gone")
    logger.info("The parent app is gone; stopping the server")
    server.should_exit = True
    time.sleep(grace)
    exit_now(0)


def watch_parent(server) -> None:
    """Stop ``server`` when the app that started this process goes away."""
    fd = take_parent_pipe(sys.stdin)
    if fd is None:
        return
    threading.Thread(
        target=stop_with_parent, args=(fd, server), name="jacked-parent-watch", daemon=True
    ).start()


# --- The command ---


def _fail(message: str) -> NoReturn:
    """Exit 1 with ``message`` on stderr: stdout holds only the JSON lines."""
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _run_server(server, sockets: list) -> None:
    """Run ``server``. uvicorn exits 3 when the app cannot start, and 3 means busy here."""
    try:
        server.run(sockets=sockets)
    except SystemExit as exc:
        if exc.code == EXIT_BUSY:
            _fail("the jacked server could not start. The lines above say why.")
        raise


def _serve(port: int, paths: ServicePaths) -> None:
    import uvicorn

    from jacked import __version__
    from jacked.api.serving import SERVER_SETTINGS
    from jacked.service.bind import create_sockets, resolve_bind, set_active_plan

    # An explicit host skips the Remote access setting, so this is loopback only.
    plan = resolve_bind(LOOPBACK, port)
    set_active_plan(plan)
    os.environ["JACKED_HOST"] = plan.primary_host
    os.environ["JACKED_PORT"] = str(port)
    try:
        sockets = create_sockets(plan)
    except OSError as exc:
        _fail(f"{exc}\nIs another process already using port {port}?")
    _write_owner(paths, port)
    config = uvicorn.Config(
        "jacked.api.main:app",
        host=plan.primary_host,
        port=port,
        log_level="warning",
        **SERVER_SETTINGS,
    )
    server = uvicorn.Server(config)
    watch_parent(server)
    print(starting_line(port, __version__), flush=True)
    _run_server(server, sockets)


def run_hosted(port: int, *, host: Optional[str] = None, reload: bool = False) -> None:
    """Serve the dashboard for a parent app until that app closes stdin."""
    global _hosted
    if host is not None or reload:
        raise click.UsageError("--hosted cannot be combined with --host or --reload.")
    if not 1 <= port <= MAX_PORT:
        raise click.UsageError(f"--hosted needs a --port between 1 and {MAX_PORT}.")
    _hosted = True

    from jacked.service.instance_ownership import ServiceLease, ServiceLeaseBusy, ServiceLeaseUnusable
    from jacked.service.lifecycle import default_service_paths

    paths = default_service_paths()
    lease = ServiceLease(paths.lease)
    try:
        lease.acquire()
    except (ServiceLeaseUnusable, OSError, ValueError) as exc:
        _fail(f"the jacked service lock is not usable: {exc}")
    except ServiceLeaseBusy:
        print(busy_line(owner_port(paths)), flush=True)
        sys.exit(EXIT_BUSY)
    try:
        _serve(port, paths)
    finally:
        _remove_owner(paths)
        lease.release()
