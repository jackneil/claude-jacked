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
- ``not_forwarded``: no such forward. No CLI and no tailscaled are this
  answer too: nothing can relay.
- ``unknown``: no answer yet, or a time-out, an error exit, or JSON that does
  not read. The old rule applies, and an INFO line names the cause type.

After a check found a forward to the service port, a check with no answer
keeps it (fail closed), and one WARNING says so. The forward is also stored
on disk (:class:`SeenStore`), so a restart keeps it. Only a check that reads
the config clears the store. No CLI or no tailscaled clears the lock (nothing
can relay), but not the store: tailscaled keeps its serve config, so a
forward comes back when tailscaled starts. While a forward is stored and
nothing can relay, the watch checks every :data:`SHORT_WINDOW_SECONDS`, so a
forward that comes back is seen within that time.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from jacked.service import serve_config
from jacked.service.serve_config import CLI_TIMEOUT_SECONDS, LocalAddresses, ServeAnswer

logger = logging.getLogger(__name__)

FORWARDED = "forwarded"
NOT_FORWARDED = "not_forwarded"
UNKNOWN = "unknown"

WINDOW_SECONDS = 30.0
# The watch window while a forward is stored and tailscaled does not run.
SHORT_WINDOW_SECONDS = CLI_TIMEOUT_SECONDS
# A check that runs longer than this is stuck: one WARNING says so.
STUCK_SECONDS = 2 * CLI_TIMEOUT_SECONDS
# The cause while no check has ended yet. It is not logged.
PENDING = "no check yet"
# The cause of a forward that the store kept from before a restart.
KEPT_AFTER_RESTART = "kept after a restart"

# The words for a kept answer on the remote-access card. No em-dashes.
_CAUSE_TEXT = {
    "TimeoutExpired": "the tailscale command did not answer in time",
    "JSONDecodeError": "the tailscale command gave an answer that jacked cannot read",
    "not a JSON object": "the tailscale command gave an answer that jacked cannot read",
    KEPT_AFTER_RESTART: "jacked started again and could not read the config yet",
}


def describe_cause(cause: str | None) -> str:
    """The card words for the cause of a kept answer.

    >>> describe_cause("TimeoutExpired"), describe_cause("exit 1")
    ('the tailscale command did not answer in time', 'the tailscale command failed')
    """
    return _CAUSE_TEXT.get(cause or "", "the tailscale command failed")


def _run_cli(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    from jacked.service.bind import run_tailscale

    return run_tailscale(args, timeout)


def read_serve_config(run: Callable | None = None, local: LocalAddresses = LocalAddresses()):
    """One check through the real CLI path (``bind.run_tailscale``) or ``run``."""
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


def _default_store_path() -> Path:
    from jacked.memory.vault import jacked_home

    return jacked_home() / ".claude" / "jacked-serve-forward.json"


class SeenStore:
    """The raw TCP forward to the service port that a check found, on disk.

    A restart reads it, so a restart with a CLI that still fails does not
    fail open. The file holds the port and its fix only (no host names).
    """

    def __init__(self, path: Callable[[], Path] = _default_store_path) -> None:
        self._path = path

    def load(self, port: int) -> dict | None:
        try:
            data = json.loads(self._path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            logger.warning("Could not read the stored tailscale serve state (%s).", type(exc).__name__)
            return None
        entry = data.get("ports", {}).get(str(port)) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            return None
        off = entry.get("off")
        return {
            "off": tuple(str(command) for command in off) if isinstance(off, list) else (),
            "foreground": bool(entry.get("foreground")),
        }

    def save(self, port: int, fix: dict | None) -> None:
        """Store the forward to ``port``, or remove the file when ``fix`` is None."""
        from jacked.atomic_io import atomic_write_text

        path = self._path()
        try:
            if fix is None:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            entry = {"off": list(fix["off"]), "foreground": bool(fix["foreground"])}
            atomic_write_text(path, json.dumps({"version": 1, "ports": {str(port): entry}}, indent=2) + "\n")
        except OSError as exc:
            logger.warning("Could not store the tailscale serve state (%s).", type(exc).__name__)


def _spawn_daemon(function: Callable[[], None]) -> None:
    threading.Thread(target=function, name="jacked-serve-forward", daemon=True).start()


class ServeForwardProbe:
    """The cached answer of one check, refreshed off the caller.

    Every argument is for tests: ``run`` (a fake CLI), ``clock`` (monotonic),
    ``spawn`` (a read-started check), ``watch_spawn`` (the watch loop),
    ``port`` (the service port), ``local`` (the bind-plan addresses),
    ``resolver`` (host names) and ``store`` (a :class:`SeenStore`, or None).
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
        resolver: Callable = serve_config.resolve,
        store: SeenStore | None = None,
    ) -> None:
        self._run, self._clock, self._window = run, clock, window
        self._spawn, self._watch_spawn = spawn, watch_spawn
        self._port = port or (lambda: service_port())
        self._local, self._resolver, self._store = local, resolver, store
        self._lock = threading.Lock()
        self._answer: ServeAnswer | None = None
        self._cause: str | None = PENDING
        self._checked_at: float | None = None
        self._checking = False
        self._claimed_at = 0.0
        self._stuck_logged = False
        self._keeping = False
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
        with self._lock:
            self._saved = fix
            if self._answer is None:
                self._answer, self._keeping, self._cause = ServeAnswer({port: fix}), True, KEPT_AFTER_RESTART
        logger.warning(
            "A raw TCP forward of tailscale serve to port %d was seen before this start. jacked "
            "keeps refusing local-only actions until a check reads the config.",
            port,
        )

    def refresh(self) -> None:
        """Run one check and keep its answer. This call blocks.

        A check with no answer after one that found a forward to the service
        port keeps that forward (fail closed): only a check that reads clears it.
        """
        port = self._port()
        self._load(port)
        try:
            answer, cause = serve_config.read_serve_config(self._run or _run_cli, self._local(), self._resolver)
        except Exception as exc:  # noqa: BLE001 - a check must never stay "running"
            answer, cause = None, type(exc).__name__
        save = new_note = False
        with self._lock:
            previous = self._answer
            keep = answer is None and previous is not None and port in previous.ports
            start_keeping = keep and not self._keeping
            self._keeping = keep
            if keep:
                self._answer, self._cause = ServeAnswer({port: previous.ports[port]}, previous.sources), cause
            else:
                self._answer, self._cause = answer, cause
            if answer is not None:
                # Only a check that read the config changes the store.
                if answer.note is None and answer.ports.get(port) != self._saved:
                    self._saved, save = answer.ports.get(port), True
                new_note = answer.note is not None and answer.note != self._note
                self._note = answer.note
            self._checked_at = self._clock()
            self._checking = False
        if start_keeping:
            logger.warning(
                "Could not re-read the tailscale serve config (%s); keeping the "
                "raw TCP forward state until a check reads the config again.",
                cause,
            )
        if new_note:
            note = answer.note[:1].upper() + answer.note[1:]
            logger.info("%s, so no raw TCP forward of tailscale serve can exist.", note)
        if save and self._store is not None:
            self._store.save(port, self._saved)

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
            elif only_when_old and self._checked_at is not None and now - self._checked_at < self._fresh_for():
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

    def _fresh_for(self) -> float:
        """How long an answer is new. Called with the lock held."""
        dormant = self._saved is not None and self._note is not None
        return min(self._window, SHORT_WINDOW_SECONDS) if dormant else self._window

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

    def next_wait(self) -> float:
        """The watch wait: short while a forward is stored and nothing can relay."""
        with self._lock:
            return self._fresh_for()

    def _watch_loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            if self._claim(only_when_old=True):
                self.refresh()
            if stop.wait(self.next_wait()):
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
        return ports.get(port, {"off": (), "foreground": False})

    def kept(self) -> tuple[bool, str | None]:
        """Whether the answer is a kept one, and the cause of the last failed check."""
        with self._lock:
            return self._keeping, (self._cause if self._keeping else None)

    def sources(self) -> frozenset[str]:
        """The addresses of this machine (not loopback) that a relayed connection comes from."""
        with self._lock:
            return self._answer.sources if self._answer else frozenset()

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

    The first check is bounded by :data:`STUCK_SECONDS`. A check that runs
    longer goes on in the background, and the server starts.
    """
    try:
        await asyncio.wait_for(asyncio.to_thread(PROBE.first_check), timeout=STUCK_SECONDS)
    except TimeoutError:
        logger.warning(
            "The first tailscale serve check did not end in %d s. The server starts, "
            "and the check goes on in the background.",
            int(STUCK_SECONDS),
        )
    PROBE.watch()


def stop_watch() -> None:
    """The app lifespan end: stop the watch thread."""
    PROBE.stop_watch()


def raw_tcp_forward_found() -> bool:
    """Whether a raw TCP forward of tailscale serve goes to this service's port."""
    return PROBE.state(service_port()) == FORWARDED


def relay_addresses() -> frozenset[str]:
    """The addresses that a connection relayed by this machine can come from.

    The relay sources of the last answer, plus each bind-plan address. A
    loopback client and a request with a forwarding header are relayed too
    (``remote_access.came_through_this_machine``).
    """
    return PROBE.sources() | plan_addresses().addresses


def raw_tcp_forward_fix() -> dict | None:
    """How to fix a raw TCP forward to this port, or None when none is found.

    ``off`` holds the commands that turn off each background forward.
    ``foreground`` says that a foreground ``tailscale serve`` command has
    one, which ends when that command stops. ``http_mode`` serves the
    dashboard in HTTP mode instead. ``kept`` says that the last check could
    not read the config, so jacked keeps the last answer, and ``kept_reason``
    says why in the card's words.
    """
    port = service_port()
    if PROBE.state(port) != FORWARDED:
        return None
    fix = PROBE.fix_for(port)
    keeping, cause = PROBE.kept()
    return {
        "off": list(fix["off"]),
        "foreground": fix["foreground"],
        "http_mode": f"tailscale serve --bg {port}",
        "kept": keeping,
        "kept_reason": describe_cause(cause) if keeping else None,
    }
