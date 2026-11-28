"""Find a raw TCP forward of ``tailscale serve`` to the dashboard port.

``tailscale serve`` has two modes. HTTP mode (``tailscale serve --bg 8321``)
proxies each request and adds forwarding headers, so
``jacked.api.remote_access.request_is_local`` sees that the client is behind
a proxy. TCP mode (``--tcp`` or ``--tls-terminated-tcp``) relays raw TCP with
no header. Then every tailnet device connects from this machine with no
forwarding header, and it looks like a browser on this machine. While such a
forward to the dashboard port exists, ``request_is_local`` says no, and
``mutation_gate.mutation_decision`` refuses every request that came in
through this machine, whatever the scope. ``jacked.service.serve_config``
reads and parses the config.

The answer is cached, and the CLI runs in a background thread, never in
the caller: ``request_is_local`` runs on the event loop, and the CLI can take
seconds. The app lifespan (:func:`start`, :func:`stop_watch`) runs one check
before the server serves, then a watch thread checks once per
:data:`WINDOW_SECONDS`. A read also starts a check when the answer is old.

The three answers for the service port:

- ``forwarded``: a raw TCP forward reaches it. A WARNING line names the fix.
- ``not_forwarded``: no such forward. No CLI is this answer too (nothing
  can relay), and so is no tailscaled when no forward was seen.
- ``unknown``: no answer yet, or a time-out, an error exit, or JSON that does
  not read. The old rule applies, and an INFO line names the cause type.

After a check found a forward to the service port, a check with no answer
keeps it (fail closed), and one WARNING says so. "tailscaled is not running"
keeps it too: tailscaled keeps its serve config, so the forward comes back
when it starts. The forward is also stored on disk (:class:`SeenStore`), so a
restart keeps it. Only a check that reads the config clears it, or no
tailscale CLI at all (Tailscale is not installed), which is logged once.
"""

from __future__ import annotations

import asyncio
import dataclasses
import ipaddress
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable

from jacked.service import serve_config
from jacked.service.serve_config import CLI_TIMEOUT_SECONDS, NO_CLI, NO_DAEMON, LocalAddresses, ServeAnswer
from jacked.service.serve_store import SeenStore  # noqa: F401 - re-exported

logger = logging.getLogger(__name__)

FORWARDED = "forwarded"
NOT_FORWARDED = "not_forwarded"
UNKNOWN = "unknown"

WINDOW_SECONDS = 30.0
# A check that runs longer than this is stuck: one WARNING says so.
STUCK_SECONDS = 2 * CLI_TIMEOUT_SECONDS
# The cause while no check has ended yet. It is not logged.
PENDING = "no check yet"
# The cause of a forward that the store kept from before a restart.
KEPT_AFTER_RESTART = "kept after a restart"
# The cause of a store that did not read (``serve_store``): fail closed.
STORE_UNREADABLE = "saved state unreadable"

# The words for a kept answer on the remote-access card. No em-dashes.
_CAUSE_TEXT = {
    "TimeoutExpired": "the tailscale command did not answer in time",
    "JSONDecodeError": "the tailscale command gave an answer that jacked cannot read",
    "not a JSON object": "the tailscale command gave an answer that jacked cannot read",
    KEPT_AFTER_RESTART: "jacked started again and could not read the config yet",
    NO_DAEMON: "Tailscale is not running",
    STORE_UNREADABLE: "the saved state could not be read",
}


def describe_cause(cause: str | None) -> str:
    """The card words for the cause of a kept answer.

    >>> describe_cause("TimeoutExpired"), describe_cause("exit 1")
    ('the tailscale command did not answer in time', 'the tailscale command failed')
    """
    return _CAUSE_TEXT.get(cause or "", "the tailscale command failed")


def _run_cli(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    from jacked.service.tailscale_cli import run_tailscale

    return run_tailscale(args, timeout)


def read_serve_config(run: Callable | None = None, local: LocalAddresses = LocalAddresses()):
    """One check through the real CLI path (``tailscale_cli.run_tailscale``) or ``run``."""
    return serve_config.read_serve_config(run or _run_cli, local)


def plan_addresses() -> LocalAddresses:
    """The addresses of the bind plan that the server published, if any."""
    from jacked.service.bind import get_active_plan

    plan = get_active_plan()
    if plan is None:
        return LocalAddresses()
    addresses, any_address = set(), False
    for text in plan.addresses:
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            continue
        addresses.add(str(address))
        any_address = any_address or address.is_unspecified
    return LocalAddresses(frozenset(addresses), any_address)


def _spawn_daemon(function: Callable[[], None]) -> None:
    threading.Thread(target=function, name="jacked-serve-forward", daemon=True).start()


class ServeForwardProbe:
    """The cached answer of one check, refreshed off the caller.

    Every argument is for tests: ``run`` (a fake CLI), ``clock`` (monotonic),
    ``spawn`` (a read-started check), ``watch_spawn`` (the watch loop),
    ``port`` (the service port), ``local`` (the bind-plan addresses) and
    ``store`` (a :class:`SeenStore`, or None).
    """

    def __init__(
        self,
        run: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
        window: float = WINDOW_SECONDS,
        spawn: Callable[[Callable[[], None]], None] = _spawn_daemon,
        watch_spawn: Callable[[Callable[[], None]], None] = _spawn_daemon,
        port: Callable[[], int] | None = None,
        local: Callable[[], LocalAddresses] = plan_addresses,
        store: SeenStore | None = None,
    ) -> None:
        self._run, self._clock, self._window = run, clock, window
        self._spawn, self._watch_spawn = spawn, watch_spawn
        self._port = port or (lambda: service_port())
        self._local, self._store = local, store
        self._lock = threading.Lock()
        self._answer: ServeAnswer | None = None
        self._cause: str | None = PENDING
        self._checked_at: float | None = None
        self._checking = False
        self._claimed_at = 0.0
        self._stuck_logged = False
        self._keeping = False
        self._unreadable_store = False
        self._loaded = False
        self._saved: dict | None = None
        self._note: str | None = None
        self._watch_stop: threading.Event | None = None
        self._logged: dict[int, str] = {}

    def _load(self, port: int) -> None:
        """Once: a forward stored before a restart is kept until a check reads."""
        if self._loaded:
            return
        self._loaded = True
        fix = self._store.load(port) if self._store is not None else None
        if fix is None:
            return
        unreadable = bool(fix.pop("unreadable", False))
        with self._lock:
            self._saved = fix
            if self._answer is None:
                self._answer, self._keeping = ServeAnswer({port: fix}), True
                self._cause = STORE_UNREADABLE if unreadable else KEPT_AFTER_RESTART
                self._unreadable_store = unreadable
        logger.warning(
            "A raw TCP forward of tailscale serve to port %d was seen before this start. jacked "
            "keeps refusing local-only actions until a check reads the config.",
            port,
        )

    def refresh(self) -> None:
        """Run one check and keep its answer. This call blocks, and it never raises.

        After a check found a forward to the service port, a check with no
        answer, or "tailscaled is not running", keeps that forward (fail
        closed). Only a check that reads the config, or no CLI at all,
        clears it. An error in a step around the CLI call keeps the answer
        as it is, and it still counts as a check.
        """
        try:
            port = self._port()
            self._load(port)
            answer, cause = self._read(port)
            self._apply(port, answer, cause)
        except Exception as exc:  # noqa: BLE001 - a check must never stay "running"
            logger.warning("A tailscale serve check failed (%s). The answer stays as it is.", type(exc).__name__)
        finally:
            with self._lock:
                self._checked_at = self._clock()
                self._checking = False

    def _read(self, port: int) -> tuple[ServeAnswer | None, str | None]:
        try:
            local = dataclasses.replace(self._local(), port=port)
            return serve_config.read_serve_config(self._run or _run_cli, local)
        except Exception as exc:  # noqa: BLE001 - a CLI step that raises is no answer
            return None, type(exc).__name__

    def _apply(self, port: int, answer: ServeAnswer | None, cause: str | None) -> None:
        wanted, save, new_note = None, False, False
        with self._lock:
            previous = self._answer
            seen = previous is not None and port in previous.ports
            if seen and answer is not None and answer.note == NO_DAEMON:
                answer, cause = None, NO_DAEMON
            keep = answer is None and seen
            start_keeping = keep and not self._keeping
            self._keeping = keep
            if keep:
                self._answer, self._cause = ServeAnswer({port: previous.ports[port]}), cause
            else:
                self._answer, self._cause, self._unreadable_store = answer, cause, False
            if answer is not None:
                # A read of the config, or no CLI at all, changes the store.
                wanted = answer.ports.get(port)
                save = answer.note in (None, NO_CLI) and wanted != self._saved
                new_note = answer.note is not None and answer.note != self._note
                self._note = answer.note
        if start_keeping:
            logger.warning(
                "Could not re-read the tailscale serve config (%s); keeping the "
                "raw TCP forward state until a check reads the config again.",
                cause,
            )
        if new_note:
            note = answer.note[:1].upper() + answer.note[1:]
            logger.info("%s, so no raw TCP forward of tailscale serve can exist.", note)
        # _saved changes only when the disk holds the new state, so a failed save is tried again.
        if save and (self._store is None or self._store.save(port, wanted)):
            with self._lock:
                self._saved = wanted

    def _claim(self, *, only_when_old: bool) -> bool:
        """Mark a check as running, unless one runs (or the answer is new).

        A running check older than :data:`STUCK_SECONDS` logs one WARNING.
        """
        stuck_for = None
        with self._lock:
            now = self._clock()
            if self._checking:
                if now - self._claimed_at > STUCK_SECONDS and not self._stuck_logged:
                    self._stuck_logged, stuck_for = True, now - self._claimed_at
                claimed = False
            elif only_when_old and self._checked_at is not None and now - self._checked_at < self._window:
                claimed = False
            else:
                self._checking, self._claimed_at, self._stuck_logged, claimed = True, now, False, True
        if stuck_for is not None:
            logger.warning(
                "A tailscale serve check has run for %d s, more than twice its %d s time-out. "
                "The answer stays as it is until the check ends.",
                int(stuck_for),
                int(CLI_TIMEOUT_SECONDS),
            )
        return claimed

    def note_stuck(self) -> None:
        """The caller logged that the running check is stuck: no second line for this stretch."""
        with self._lock:
            if self._checking:
                self._stuck_logged = True

    def first_check(self) -> None:
        """Run a check now, in this thread, unless one runs. This call blocks."""
        if self._claim(only_when_old=False):
            self.refresh()

    def prime(self) -> None:
        """Start a check in the background when the answer is old or missing."""
        if self._claim(only_when_old=True):
            self._spawn(self.refresh)

    def watch(self) -> None:
        """Check once per window on a background thread, until :meth:`stop_watch`."""
        with self._lock:
            if self._watch_stop is not None:
                return
            stop = self._watch_stop = threading.Event()
        self._watch_spawn(lambda: self._watch_loop(stop))

    def stop_watch(self) -> None:
        with self._lock:
            stop, self._watch_stop = self._watch_stop, None
        if stop is not None:
            stop.set()

    def _watch_loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            if self._claim(only_when_old=True):
                self.refresh()
            if stop.wait(self._window):
                return

    def state(self, port: int) -> str:
        """:data:`FORWARDED`, :data:`NOT_FORWARDED` or :data:`UNKNOWN` for ``port``.

        It never waits for the CLI: it gives the last answer and starts a new
        check when that answer is old.
        """
        self.prime()
        with self._lock:
            answer, cause = self._answer, self._cause
        if answer is None:
            state = UNKNOWN
        else:
            state = FORWARDED if port in answer.ports else NOT_FORWARDED
        self._log_change(port, state, cause)
        return state

    def fix_for(self, port: int) -> dict:
        """The fix for the raw TCP forwards to ``port`` (last answer)."""
        with self._lock:
            ports = self._answer.ports if self._answer else {}
        return ports.get(port, {"off": (), "foreground": False, "by_name": False})

    def kept(self) -> tuple[bool, str | None]:
        """Whether the answer is a kept one, and the cause of the last failed check."""
        with self._lock:
            return self._keeping, (self._cause if self._keeping else None)

    def unreadable_store(self) -> bool:
        """Whether the kept forward came from a store that did not read (no check read the config since)."""
        with self._lock:
            return self._keeping and self._unreadable_store

    def _fix_text(self, port: int) -> str:
        fix = self.fix_for(port)
        steps = []
        if fix["off"]:
            steps.append("run " + " and ".join(f"`{command}`" for command in fix["off"]))
        if fix["foreground"]:
            steps.append("stop the `tailscale serve` command that runs in the foreground")
        return ", and ".join(steps)

    def _log_change(self, port: int, state: str, cause: str | None) -> None:
        if state == UNKNOWN and cause == PENDING:
            # Nothing is known yet. The first check that ends is logged.
            return
        with self._lock:
            before = self._logged.get(port)
            if before == state:
                return
            self._logged[port] = state
        if state == FORWARDED:
            logger.warning(
                "tailscale serve forwards raw TCP to port %d. Tailnet devices then "
                "connect through this machine, so jacked refuses every change that "
                "comes in through this machine. Fix: %s, or use HTTP mode: "
                "`tailscale serve --bg %d`.",
                port,
                self._fix_text(port),
                port,
            )
        elif state == NOT_FORWARDED and before == FORWARDED:
            logger.warning(
                "The raw TCP forward of tailscale serve to port %d is gone. "
                "Local actions from this machine are allowed again.",
                port,
            )
        elif state == UNKNOWN:
            logger.info(
                "Could not read the tailscale serve config (%s). jacked cannot see "
                "a raw TCP forward to port %d, and keeps its usual local rule.",
                cause,
                port,
            )


def service_port() -> int:
    """The port that this service listens on: the bound plan, else JACKED_PORT."""
    from jacked.service.bind import get_active_plan

    plan = get_active_plan()
    if plan is not None:
        return plan.port
    try:
        return int(os.environ.get("JACKED_PORT", "8321"))
    except ValueError:
        return 8321


PROBE = ServeForwardProbe(store=SeenStore())


async def start() -> None:
    """The app lifespan start: one check before the server serves, then the watch.

    The first check runs on a daemon thread, bounded by :data:`STUCK_SECONDS`.
    A check that runs longer goes on in the background, and no executor
    thread holds the shutdown of the loop. The server always starts.
    """
    try:
        await asyncio.wait_for(_first_check_on_a_daemon_thread(), timeout=STUCK_SECONDS)
    except TimeoutError:
        PROBE.note_stuck()
        logger.warning(
            "The first tailscale serve check did not end in %d s. The server starts, "
            "and the check goes on in the background.",
            int(STUCK_SECONDS),
        )
    except Exception as exc:  # noqa: BLE001 - the server always starts
        logger.warning("The first tailscale serve check failed (%s). The server starts.", type(exc).__name__)
    try:
        PROBE.watch()
    except Exception as exc:  # noqa: BLE001 - the server always starts
        logger.warning("The tailscale serve watch did not start (%s).", type(exc).__name__)


def _first_check_on_a_daemon_thread() -> asyncio.Future:
    """Run ``PROBE.first_check`` on a daemon thread. The future ends when it ends."""
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def finish(error: Exception | None) -> None:
        if done.done():  # start() stopped waiting (its bound passed)
            return
        if error is None:
            done.set_result(None)
        else:
            done.set_exception(error)

    def check() -> None:
        error = None
        try:
            PROBE.first_check()
        except Exception as exc:  # noqa: BLE001 - start() logs it
            error = exc
        try:
            loop.call_soon_threadsafe(finish, error)
        except RuntimeError:
            pass  # the loop closed after start() returned

    _spawn_daemon(check)
    return done


def stop_watch() -> None:
    """The app lifespan end: stop the watch thread."""
    PROBE.stop_watch()


def raw_tcp_forward_found() -> bool:
    """Whether a raw TCP forward of tailscale serve goes to this service's port."""
    return PROBE.state(service_port()) == FORWARDED


def is_this_machine(ip: str) -> bool:
    """Whether ``ip`` is an address of this machine (a bind-plan address, or ``serve_config.is_own_address``).

    tailscaled dials a raw TCP forward from this machine, so a relayed
    connection comes from an address of this machine. A host-name target is
    not resolved (``serve_config``), so the test is on the client address.
    """
    return ip in plan_addresses().addresses or serve_config.is_own_address(ip)


def raw_tcp_forward_fix() -> dict | None:
    """How to fix a raw TCP forward to this port, or None when none is found.

    ``off`` holds the commands that turn off each background forward.
    ``foreground`` says that a foreground ``tailscale serve`` command has
    one, which ends when that command stops. ``http_mode`` serves the
    dashboard in HTTP mode instead. ``kept`` says that the last check could
    not read the config, so jacked keeps the last answer, and ``kept_reason``
    says why in the card's words. ``daemon_down`` says that the reason is
    "Tailscale is not running". ``by_name`` says that a forward names a host:
    jacked cannot see how Tailscale resolves it, so it counts the forward.
    ``unreadable_store`` says that the kept forward came from a saved state
    that jacked could not read (``serve_store``).
    """
    port = service_port()
    if PROBE.state(port) != FORWARDED:
        return None
    fix = PROBE.fix_for(port)
    keeping, cause = PROBE.kept()
    return {
        "unreadable_store": PROBE.unreadable_store(),
        "off": list(fix["off"]),
        "foreground": fix["foreground"],
        "http_mode": f"tailscale serve --bg {port}",
        "by_name": fix["by_name"],
        "kept": keeping,
        "kept_reason": describe_cause(cause) if keeping else None,
        "daemon_down": keeping and cause == NO_DAEMON,
    }
