"""Keep this computer awake while the jacked service runs.

The service holds one request with the operating system that stops the sleep
that follows a time with no input. The user turns it on for a number of
minutes, or until they turn it off, from the tray, the menu bar, the
dashboard or ``jacked awake``.

``jacked.service.keep_awake_holds`` makes the request of each system: a power
request on Windows, ``caffeinate`` on macOS. Any other system is not supported.

A closed lid is not idle sleep, so the request does not stop it.
``jacked.service.keep_awake_lid`` covers it where it can (Windows): it makes
a closed lid do nothing for the time of the hold and puts the setting back.
The power button and the Sleep menu still put the computer to sleep, and the
status says what a closed lid does.

The operating system drops the request when the process ends. The lid
setting belongs to the computer: a service that stops puts it back, and a
service that died puts it back when it starts again. The wanted state is stored
under an internal settings key, so a service that starts again (an upgrade,
the Restart item) takes the request again until its time has passed.
"""

from __future__ import annotations

import atexit
import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from jacked import usage_events
from jacked.service import keep_awake_lid
from jacked.service.keep_awake_holds import (  # noqa: F401 - the names that callers and tests use here
    MacHold,
    WindowsHold,
    at_console_end,
    modern_standby,
    open_hold,
    supported,
)

logger = logging.getLogger(__name__)

# The leading underscore keeps the key out of the settings list and away from
# the generic settings route: only this module writes it.
SETTING_KEY = "_keep_awake_until"
# The stored value of a hold with no end.
FOREVER = "forever"
# The longest timed hold, in minutes (24 hours).
MAX_MINUTES = 1440
# How often the watch looks at the clock and at the hold, at most.
CHECK_SECONDS = 30.0

# User-facing copy: no em-dash.
NOTE_LID = (
    "A closed lid does not put this laptop to sleep while Keep Awake is on."
    " A closed laptop at work gets hot: keep it out of a bag."
)
NOTE_LID_SLEEPS = "If this computer has a lid, closing it still puts it to sleep."
NOTE_BUTTONS = "The power button and the Sleep menu still put this computer to sleep."
NOTE_SCREEN = (
    "The screen stays on too, because on this computer Windows goes to sleep soon after the screen turns off."
)
NOT_SUPPORTED_TEXT = "Jacked can keep a Windows PC or a Mac awake. It cannot on this system."
FAILED_TEXT = "Jacked asked the system to stay awake and the system refused. The service log has the reason."



def wanted(value: Optional[str], now: datetime) -> tuple[bool, Optional[datetime]]:
    """``(a hold is wanted, when it ends)`` for a stored value. No end is None.

    A time that has passed, a time with no time zone, a time later than the
    longest hold and a value that is not a time all mean no hold: a value
    that this module did not write never keeps the computer awake.

    >>> now = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
    >>> wanted("", now), wanted(None, now)
    ((False, None), (False, None))
    >>> wanted("forever", now)
    (True, None)
    >>> wanted("2027-01-01T13:00:00+00:00", now)
    (True, datetime.datetime(2027, 1, 1, 13, 0, tzinfo=datetime.timezone.utc))
    >>> wanted("2027-01-01T12:00:00+00:00", now)
    (False, None)
    >>> wanted("2027-01-02T12:00:01+00:00", now)
    (False, None)
    >>> wanted("2027-01-01T13:00:00", now), wanted("soon", now)
    ((False, None), (False, None))
    """
    if not value:
        return False, None
    if value == FOREVER:
        return True, None
    try:
        ends = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False, None
    if ends.tzinfo is None or ends <= now or ends - now > timedelta(minutes=MAX_MINUTES):
        return False, None
    return True, ends


def _note(able: bool, lid: str, screen: bool) -> str:
    """The sentences under the switch: what a closed lid does (``lid``), and a screen that stays on.

    >>> _note(False, keep_awake_lid.AWAKE, True) == NOT_SUPPORTED_TEXT
    True
    >>> _note(True, keep_awake_lid.NO_LID, False) == NOTE_BUTTONS
    True
    >>> _note(True, keep_awake_lid.SLEEPS, True) == " ".join([NOTE_SCREEN, NOTE_LID_SLEEPS, NOTE_BUTTONS])
    True
    >>> _note(True, keep_awake_lid.AWAKE, False) == " ".join([NOTE_LID, NOTE_BUTTONS])
    True
    """
    if not able:
        return NOT_SUPPORTED_TEXT
    lid_notes = {keep_awake_lid.AWAKE: [NOTE_LID], keep_awake_lid.SLEEPS: [NOTE_LID_SLEEPS]}
    return " ".join([*([NOTE_SCREEN] if screen else []), *lid_notes.get(lid, []), NOTE_BUTTONS])


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Keeper:
    """The one hold of a service process, and the stored state that outlives it.

    The stored state is the truth for every jacked server on this computer
    (a ``jacked webux`` can run beside the service, each with its own
    keeper): every keeper reads the stored state at each check and follows
    it. So a hold that was turned off in one server ends in the other too, and
    a server that holds nothing takes the hold that another server stored,
    which makes its controls show it and able to turn it off.

    Every change goes through the lock. ``opener``, ``clock``, ``is_supported``
    and ``keeps_screen`` are arguments so that a test takes no real request.

    >>> class Store:
    ...     def __init__(self): self.values = {}
    ...     def get_setting(self, key): return self.values.get(key)
    ...     def set_setting(self, key, value): self.values[key] = value
    >>> class Hold:
    ...     opened = 0
    ...     def __init__(self, screen): Hold.opened += 1; self.open = True; Hold.last = self
    ...     def alive(self): return self.open
    ...     def close(self): self.open = False
    >>> clock = [datetime(2027, 1, 1, 12, tzinfo=timezone.utc)]
    >>> store = Store()
    >>> keeper = Keeper(opener=Hold, clock=lambda: clock[0], is_supported=lambda: True, keeps_screen=lambda: False)
    >>> keeper.status()["active"]
    False
    >>> state = keeper.turn_on(store, 60)
    >>> state["active"], state["until"], store.values[SETTING_KEY]
    (True, '2027-01-01T13:00:00+00:00', '2027-01-01T13:00:00+00:00')
    >>> keeper.turn_on(store, None)["until"] is None, store.values[SETTING_KEY], Hold.opened
    (True, 'forever', 1)
    >>> keeper.shutdown(); keeper.status()["active"], store.values[SETTING_KEY]
    (False, 'forever')
    >>> keeper.resume(store)["active"], Hold.opened
    (True, 2)
    >>> keeper.turn_off(store)["active"], store.values[SETTING_KEY]
    (False, '')
    >>> _ = keeper.turn_on(store, 30); clock[0] += timedelta(minutes=31)
    >>> keeper.check(); keeper.status()["active"], store.values[SETTING_KEY]
    (False, '')

    The system lost the request (``caffeinate`` died), and the check takes it again:

    >>> _ = keeper.turn_on(store, None); opened = Hold.opened; Hold.last.open = False
    >>> keeper.check(); keeper.status()["active"], Hold.opened - opened
    (True, 1)

    A second server holds the same stored state and follows each change of it:

    >>> other = Keeper(opener=Hold, clock=lambda: clock[0], is_supported=lambda: True, keeps_screen=lambda: False)
    >>> other.resume(store)["active"]
    True
    >>> until = keeper.turn_on(store, 60)["until"]; other.check(); other.status()["until"] == until
    True
    >>> _ = keeper.turn_on(store, None); clock[0] += timedelta(minutes=61)
    >>> other.check(); other.status()["active"], store.values[SETTING_KEY]
    (True, 'forever')
    >>> _ = keeper.turn_off(store); other.check(); other.status()["active"]
    False

    A server that holds nothing follows the stored state too, and its Turn Off ends the hold of the other:

    >>> idle = Keeper(opener=Hold, clock=lambda: clock[0], is_supported=lambda: True, keeps_screen=lambda: False)
    >>> idle.resume(store)["active"]
    False
    >>> _ = keeper.turn_on(store, None); idle.check(); idle.status()["active"]
    True
    >>> _ = idle.turn_off(store); keeper.check(); keeper.status()["active"]
    False
    >>> keeper.shutdown(); other.shutdown(); idle.shutdown()

    The cover of a closed lid, and its put-back at each end of the hold, are
    tests in ``tests/unit/service/test_keep_awake.py``.
    """

    def __init__(
        self,
        *,
        opener: Optional[Callable[[bool], Any]] = None,
        clock: Callable[[], datetime] = _utc_now,
        is_supported: Callable[[], bool] = supported,
        keeps_screen: Callable[[], bool] = modern_standby,
        lid: Any = None,
    ) -> None:
        self._opener = opener
        self._clock = clock
        self._is_supported = is_supported
        self._keeps_screen = keeps_screen
        # A keeper with its own opener takes no real request, so it changes no real lid setting either.
        self._lid = lid if lid is not None else (keep_awake_lid.SYSTEM if opener is None else keep_awake_lid.NONE)
        self._lid_covered = False
        self._lock = threading.RLock()
        self._hold: Any = None
        self._until: Optional[datetime] = None
        self._screen = False
        self._failed = False
        self._db: Any = None
        # The stored value that this keeper wrote or took over. None: not known
        # (the write failed), so the check does not follow the stored state.
        self._value: Optional[str] = None
        self._wake = threading.Event()
        self._watch: Optional[threading.Thread] = None
        self._stopped = False  # after shutdown: the watch ends and a check does nothing

    def status(self) -> dict[str, Any]:
        """What every surface shows. ``active`` is true only while the system holds the request."""
        with self._lock:
            able = self._is_supported()
            active = self._hold is not None
            lid = self._lid.kind() if able else keep_awake_lid.NO_LID
            if active and lid == keep_awake_lid.AWAKE and not self._lid_covered:
                lid = keep_awake_lid.SLEEPS  # the system refused the change
            return {
                "supported": able,
                "active": active,
                "until": self._until.isoformat() if active and self._until else None,
                "screen_on": active and self._screen,
                "lid": lid,
                "note": _note(able, lid, able and bool(self._screen if active else self._keeps_screen())),
                "error": FAILED_TEXT if self._failed else None,
            }

    def turn_on(self, db, minutes: Optional[int]) -> dict[str, Any]:
        """Hold for ``minutes`` (1 to ``MAX_MINUTES``), or with no end for None. The new status."""
        if minutes is not None and not 1 <= minutes <= MAX_MINUTES:
            raise ValueError(f"minutes must be from 1 to {MAX_MINUTES}")
        with self._lock:
            self._db = db if db is not None else self._db  # the lid cover stores what it found
            until = None if minutes is None else self._clock() + timedelta(minutes=minutes)
            if self._take(until):
                self._store(db, FOREVER if until is None else until.isoformat())
            return self.status()

    def turn_off(self, db) -> dict[str, Any]:
        """Drop the hold and forget the stored state. The new status."""
        with self._lock:
            self._db = db if db is not None else self._db
            self._release()
            self._failed = False
            self._store(db, "")
            return self.status()

    def resume(self, db) -> dict[str, Any]:
        """Take the stored hold again when its time has not passed (the service started)."""
        with self._lock:
            self._db = db
            try:
                value = db.get_setting(SETTING_KEY) if db is not None else None
            except Exception as exc:  # noqa: BLE001 - the service starts without the hold
                logger.warning("Keep Awake: the stored state did not read (%s)", type(exc).__name__)
                return self.status()
            hold_wanted, until = wanted(value, self._clock())
            if hold_wanted:
                self._take(until)
                self._value = value
            elif value:
                logger.info("Keep Awake: the stored time has passed or is not a time, it is not taken again")
                self._store(db, "")
            else:
                self._value = ""
            if not hold_wanted and self._is_supported():
                self._lid.restore(db)  # a service that died with the lid covered
            if db is not None and self._is_supported():
                self._start_watch()  # also with no hold: another server may store one
            return self.status()

    def shutdown(self) -> None:
        """Drop the hold and keep the stored state (the service stops)."""
        with self._lock:
            if self._stopped:
                return  # the app stop, then the interpreter exit: another server may hold the lid by now
            self._stopped = True
            self._release()

    def check(self) -> None:
        """Follow the stored state, drop a hold whose time has passed, take again a hold that the system lost."""
        with self._lock:
            if self._stopped:
                return
            now = self._clock()
            stored = self._read()
            if stored is not None and self._value is not None and stored != self._value:
                # Another jacked server on this computer changed it. A refused take is not tried again.
                self._value = stored
                hold_wanted, until = wanted(stored, now)
                if hold_wanted:
                    logger.info("Keep Awake: following the change of another jacked server on this computer")
                    self._take(until)
                elif self._hold is not None:
                    logger.info("Keep Awake: turned off by another jacked server on this computer")
                    self._release()
                return
            if self._hold is None:
                return
            if self._until is not None and now >= self._until:
                logger.info("Keep Awake: the time has passed, the computer may sleep again")
                self._release()
                if stored is not None and stored == self._value:  # never erase a value that is not this keeper's
                    self._store(self._db, "")
            elif not self._hold.alive():
                logger.warning(
                    "Keep Awake: the system lost the request (exit code %s), taking it again",
                    getattr(self._hold, "exit_code", None),
                )
                self._take(self._until)
            else:
                # The user chose another power scheme, or another server put the setting back.
                self._lid_covered = bool(self._lid.cover(self._db))

    def _take(self, until: Optional[datetime]) -> bool:
        """Hold until ``until``. An open hold is kept, so changing the time leaves no gap."""
        if not self._is_supported():
            return False
        if self._hold is not None and not self._hold.alive():
            self._release()
        if self._hold is None:
            screen = bool(self._keeps_screen())
            try:
                self._hold = (self._opener or open_hold)(screen)
            except Exception as exc:  # noqa: BLE001 - OSError from the system, or a missing program
                logger.warning("Keep Awake: the system refused the request (%s: %s)", type(exc).__name__, exc)
                self._failed = True
                self._until = None
                self._lid_covered = False
                self._lid.restore(self._db)  # a service that died with the lid covered, and no hold now
                return False
            self._screen = screen
            logger.info("Keep Awake: on%s", ", the screen too" if screen else "")
        self._failed = False
        self._until = until
        self._lid_covered = bool(self._lid.cover(self._db))
        self._start_watch()
        usage_events.bump()  # the menu bar reads its summary again within a second
        return True

    def _release(self) -> None:
        hold, self._hold = self._hold, None
        self._until = None
        self._screen = False
        self._wake.set()
        self._lid_covered = False
        if self._is_supported():  # also with no hold: a service that died left the lid covered
            self._lid.restore(self._db)
        if hold is None:
            return
        try:
            hold.close()
        except Exception as exc:  # noqa: BLE001 - the process end drops the request anyway
            logger.warning("Keep Awake: the request did not close (%s)", type(exc).__name__)
        logger.info("Keep Awake: off")
        usage_events.bump()  # also when the time ran out, which no API call announces

    def _store(self, db, value: str) -> None:
        self._db = db if db is not None else self._db
        self._value = None
        if self._db is None:
            logger.warning("Keep Awake: no settings store, the state does not outlive this process")
            return
        try:
            self._db.set_setting(SETTING_KEY, value)
            self._value = value
        except Exception as exc:  # noqa: BLE001 - the hold still works until the service stops
            logger.warning("Keep Awake: the state was not stored (%s)", type(exc).__name__)

    def _read(self) -> Optional[str]:
        """The stored value ("" for none), or None when it cannot be read."""
        if self._db is None:
            return None
        try:
            return self._db.get_setting(SETTING_KEY) or ""
        except Exception as exc:  # noqa: BLE001 - the hold goes on by its own time
            logger.debug("Keep Awake: the stored state did not read (%s)", type(exc).__name__)
            return None

    def _start_watch(self) -> None:
        self._stopped = False
        self._wake.set()  # a running watch reads the new time at once
        if self._watch is not None and self._watch.is_alive():
            return
        self._watch = threading.Thread(target=self._watch_loop, name="jacked-keep-awake", daemon=True)
        self._watch.start()

    def _watch_loop(self) -> None:
        """Run ``check`` at the end time and every ``CHECK_SECONDS``, by the wall clock.

        The wall clock, not a timer: a computer that slept anyway (a closed
        lid) wakes up past the end time, and the next check sees it. With no
        hold the watch goes on while there is a stored state to follow.
        """
        while True:
            with self._lock:
                if self._stopped or (self._hold is None and self._db is None):
                    self._watch = None
                    return
                self._wake.clear()
                left = CHECK_SECONDS
                if self._hold is not None and self._until is not None:
                    left = min(left, max((self._until - self._clock()).total_seconds(), 0.0))
            self._wake.wait(left)
            try:
                self.check()
            except Exception:  # noqa: BLE001 - the watch must not die with the hold open
                logger.exception("Keep Awake: the check failed")


# The keeper of this process. The app lifespan resumes it and shuts it down.
KEEPER = Keeper()
# A process that ends before the lifespan does (Ctrl+C in a console, a tray Stop that
# outruns the teardown) must still put the lid setting back. A second shutdown does nothing.
atexit.register(KEEPER.shutdown)
_guarded = False


def guard_console_end() -> None:
    """Put the lid setting back when Windows ends this process with no Python exit.

    A closed console window runs no ``atexit`` handler. The app calls this
    when it starts: by then the service has installed its own console
    handler, and Windows calls the newest one first. Only where a lid is
    covered: nothing else of Keep Awake outlives the process. A sign-out and
    a shutdown are not caught: the next start of the service puts it back.
    """
    global _guarded
    if not _guarded and keep_awake_lid.SYSTEM.kind() == keep_awake_lid.AWAKE:
        _guarded = at_console_end(lambda: KEEPER.shutdown())
