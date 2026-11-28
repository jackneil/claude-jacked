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
seconds. The app lifespan (``jacked.service.serve_lifespan``) runs one
check before the server serves, then a watch thread checks once per
:data:`WINDOW_SECONDS`. A read also starts a check when the answer is old.

The three answers for the service port:

- ``forwarded``: a raw TCP forward reaches it. A WARNING line names the fix.
- ``not_forwarded``: no such forward. No CLI with no sign of tailscaled is
  this answer too (nothing can relay), and so is no tailscaled when no
  forward was seen.
- ``unknown``: no answer yet, or a time-out, an error exit, or JSON that does
  not read. The old rule applies, and an INFO line names the cause type.

After a check found a forward to the service port, a check with no answer
keeps it (fail closed), and one WARNING says so. "tailscaled is not running"
keeps it too: jacked cannot read the config, and a background forward
(``--bg``) can come back when tailscaled starts (ruling V1). The forward is
also stored on disk (:class:`SeenStore`), so a
restart keeps it. Only a check that reads the config clears it, or no
tailscale CLI and no sign of tailscaled on two checks one window apart
(Tailscale is not installed), which is logged once.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable

from jacked.service import serve_config
from jacked.service.serve_config import (
    CLI_NOT_FOUND,
    CLI_TIMEOUT_SECONDS,
    NO_CLI,
    NO_DAEMON,
    LocalAddresses,
    ServeAnswer,
)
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
# The logged state of a port whose forward the store kept from before a start.
_LOADED = "loaded"
# The disk state of a store that holds text that jacked did not write: no fix equals it.
_REWRITE = object()

# The INFO line of a good answer with no config read (L-F2, L-F5).
_NOTE_TEXT = {
    NO_CLI: "jacked found no tailscale CLI and no sign of tailscaled on this machine, "
    "so nothing here can relay a raw TCP forward.",
    NO_DAEMON: "tailscaled is not running, and jacked saw no raw TCP forward before, "
    "so it keeps its usual local rule.",
}


def _run_cli(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    from jacked.service.tailscale_cli import run_tailscale

    return run_tailscale(args, timeout)


def read_serve_config(run: Callable | None = None, local: LocalAddresses = LocalAddresses()):
    """One check through the real CLI path (``tailscale_cli.run_tailscale``) or ``run``."""
    return serve_config.read_serve_config(run or _run_cli, local)


def plan_addresses() -> LocalAddresses:
    """Where this dashboard listens: the bind plan, else ``JACKED_HOST``.

    ``jacked webux --reload`` publishes no plan and binds ``JACKED_HOST``. A
    host that is not an IP literal (``--host studio.local``) sets
    ``any_address``, so the address test decides (fail closed).
    """
    from jacked.service.bind import get_active_plan

    plan = get_active_plan()
    hosts = plan.addresses if plan is not None else (os.environ.get("JACKED_HOST") or "127.0.0.1",)
    addresses, any_address = set(), False
    for text in hosts:
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            any_address = True
            continue
        addresses.add(serve_config._plain(address))  # no IPv6 zone (ruling R3-g)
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
        self._kept_logged = False
        self._unreadable_store = False
        self._no_cli_since: float | None = None
        self._cli_warned = False
        self._loaded = False
        self._saved: dict | object | None = None
        # The signs of the last check with no CLI found and a sign (R4-h).
        self._cli_evidence: tuple = ()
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
        rewrite = bool(fix.pop("rewrite", False)) or unreadable
        with self._lock:
            # A good read writes or removes a file with dropped text (ruling R3-h).
            self._saved = _REWRITE if rewrite else fix
            if self._answer is None:
                self._answer, self._keeping = ServeAnswer({port: fix}), True
                self._cause = STORE_UNREADABLE if unreadable else KEPT_AFTER_RESTART
                self._unreadable_store = unreadable
                # A clear logs "is gone"; the first failed check logs its cause type.
                self._logged.setdefault(port, _LOADED)
        if unreadable:
            return  # jacked read no record: serve_store logged that it counts a forward.
        logger.warning(
            "A raw TCP forward of tailscale serve to port %d was seen before this start. jacked "
            "keeps refusing every change that comes in through this machine until a check reads the config.",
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
            answer, cause, signs = self._read(port)
            self._apply(port, answer, cause, signs)
        except Exception as exc:  # noqa: BLE001 - a check must never stay "running"
            logger.warning("A tailscale serve check failed (%s). The answer stays as it is.", type(exc).__name__)
        finally:
            with self._lock:
                self._checked_at = self._clock()
                self._checking = False

    def _read(self, port: int) -> tuple[ServeAnswer | None, str | None, list]:
        signs: list = []
        try:
            local = dataclasses.replace(self._local(), port=port)
            return (*serve_config.read_serve_config(self._run or _run_cli, local, seen_signs=signs), signs)
        except Exception as exc:  # noqa: BLE001 - a CLI step that raises is no answer
            return None, type(exc).__name__, signs

    def _apply(self, port: int, answer: ServeAnswer | None, cause: str | None, signs=()) -> None:
        wanted, save, new_note = None, False, False
        with self._lock:
            # The log and the card name what this check read, with no later scan (R4-h).
            self._cli_evidence = tuple(signs) if cause == CLI_NOT_FOUND else ()
            previous = self._answer
            seen = previous is not None and port in previous.ports
            answer, cause = self._hold(seen, answer, cause)
            keep = answer is None and seen
            start_keeping = keep and not self._kept_logged
            self._keeping = self._kept_logged = keep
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
            logger.info(_NOTE_TEXT[answer.note])
        self._warn_cli_not_found(cause)
        # _saved changes only when the disk holds the new state, so a failed save is tried again.
        if save and (self._store is None or self._store.save(port, wanted)):
            with self._lock:
                self._saved = wanted

    def _hold(self, seen: bool, answer: ServeAnswer | None, cause: str | None):
        """A good answer that does not clear a seen forward (rulings V1 and F3).

        "tailscaled is not running" keeps it: no check can read the config.
        No CLI clears it only when the miss holds on two checks one window
        apart (with no sign of tailscaled on each, see ``serve_config``). One
        locator miss is not evidence. Call it with the lock held.
        """
        note = answer.note if answer is not None else None
        if not seen or note not in (NO_CLI, NO_DAEMON):
            self._no_cli_since = None
            return answer, cause
        if note == NO_DAEMON:
            self._no_cli_since = None
            return None, NO_DAEMON
        now = self._clock()
        since = self._no_cli_since = now if self._no_cli_since is None else self._no_cli_since
        if now - since < self._window:
            return None, NO_CLI
        self._no_cli_since = None
        return answer, cause

    def _warn_cli_not_found(self, cause: str | None) -> None:
        """One WARNING for each stretch of checks with no CLI found and a sign of Tailscale.

        The words are those of the card (``serve_fix.cli_not_found_warning``):
        constants of the code only, because ``GET /api/logs/server`` returns
        the log, and under a raw TCP forward a relayed tailnet device reads it
        as 127.0.0.1 (round 4, addition 1). The signs come from the check (R4-h).
        """
        if cause != CLI_NOT_FOUND:
            self._cli_warned = False
            return
        if self._cli_warned:
            return
        self._cli_warned = True
        from jacked.service.serve_fix import cli_not_found_warning

        logger.warning("%s", cli_not_found_warning(*self.cli_evidence()))

    def snapshot(self, port: int) -> dict:
        """What the card reads, from one check under one lock (ruling R5-g).

        The state of ``port``, its fix, the kept flag and cause, the signs that
        jacked found, the paths that it could not check, and the store flag. Like
        :meth:`state`, it starts a new check when the answer is old.
        """
        self.prime()
        with self._lock:
            answer, cause, keeping = self._answer, self._cause, self._keeping
            signs, unreadable = self._cli_evidence, self._keeping and self._unreadable_store
        ports = answer.ports if answer is not None else {}
        state = UNKNOWN if answer is None else (FORWARDED if port in ports else NOT_FORWARDED)
        self._log_change(port, state, cause)
        return {
            "state": state,
            "fix": ports.get(port, {"off": (), "foreground": False, "by_name": False}),
            "keeping": keeping,
            "cause": cause if keeping else None,
            "found": tuple(s for s in signs if not s.error),
            "unchecked": tuple(s for s in signs if s.error),
            "unreadable_store": unreadable,
        }

    def cli_evidence(self) -> tuple[tuple, tuple]:
        """The signs that the last no-CLI check found, and the paths that it could not check."""
        with self._lock:
            signs = self._cli_evidence
        return tuple(s for s in signs if not s.error), tuple(s for s in signs if s.error)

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
            serve_config.flush_bind_warnings()  # a folded count waits at most one tick (ruling PR2-B)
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

    def _fix_text(self, port: int) -> str:
        fix = self.fix_for(port)
        steps = []
        if fix["off"]:
            steps.append("run " + " and ".join(f"`{command}`" for command in fix["off"]))
        if fix["foreground"]:
            steps.append("stop the `tailscale serve` command that runs in the foreground")
        # A store that did not read has no commands: `tailscale serve status` shows them.
        text = ", and ".join(steps) or "run `tailscale serve status` and turn off each raw TCP forward to this port"
        # An off command fails while tailscaled is down: start it first.
        return f"start Tailscale, then {text}" if self.kept() == (True, NO_DAEMON) else text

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
                "jacked counts a raw TCP forward of tailscale serve to port %d. Tailnet devices "
                "then connect through this machine, so jacked refuses every change that "
                "comes in through this machine. Fix: %s. Then, to keep remote access, "
                "use HTTP mode: `tailscale serve --bg %d`.",
                port,
                self._fix_text(port),
                port,
            )
        elif state == NOT_FORWARDED and before in (FORWARDED, _LOADED):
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


def raw_tcp_forward_found() -> bool:
    """Whether a raw TCP forward of tailscale serve goes to this service's port."""
    return PROBE.state(service_port()) == FORWARDED


def is_this_machine(ip: str) -> bool:
    """Whether ``ip`` is an address of this machine (a bind-plan address, or ``serve_config.is_own_address``).

    tailscaled dials a raw TCP forward from this machine, so a relayed
    connection comes from an address of this machine. A host-name target is
    not resolved (``serve_config``), so the test is on the client address.
    """
    return serve_config._plain(ip) in plan_addresses().addresses or serve_config.is_own_address(ip)
