"""Keep this computer awake while the jacked service runs.

The service holds one request with the operating system that stops the sleep
that follows a time with no input. The user turns it on for a number of
minutes, or until they turn it off, from the tray, the menu bar, the
dashboard or ``jacked awake``.

What the request is on each system:

- Windows: a power request (``PowerCreateRequest``, then ``PowerSetRequest``
  with ``PowerRequestSystemRequired``). It belongs to the process and not to
  a thread, so any thread may make it and clear it. On a computer with Modern
  Standby the request keeps the screen on too
  (``PowerRequestDisplayRequired``): there Windows goes to standby when the
  screen turns off, and on battery it ends a system request 5 minutes later
  (Microsoft, "PowerSetRequest function", Remarks).
- macOS: ``caffeinate -i -w <pid of this process>``. It holds off idle sleep
  and ends when this process ends.
- Any other system: not supported.

No request of an ordinary program stops the sleep of a closed lid, the power
button or the Sleep menu, so this one does not either, and the status says so.

The operating system drops the request when the process ends. A service that
stops or dies never leaves the computer awake. The wanted state is stored
under an internal settings key, so a service that starts again (an upgrade,
the Restart item) takes the request again until its time has passed.
"""

from __future__ import annotations

import functools
import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from jacked import usage_events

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
NOTE_LIMITS = "It does not stop sleep when you close the lid, press the power button or choose Sleep."
NOTE_SCREEN = (
    "The screen stays on too, because on this computer Windows goes to sleep soon after the screen turns off."
)
NOT_SUPPORTED_TEXT = "Jacked can keep a Windows PC or a Mac awake. It cannot on this system."
FAILED_TEXT = "Jacked asked the system to stay awake and the system refused. The service log has the reason."

_CAFFEINATE = "/usr/bin/caffeinate"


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


@functools.lru_cache(maxsize=1)
def modern_standby() -> bool:
    """True when this Windows computer sleeps by Modern Standby (S0 low power idle).

    It reads ``AoAc`` of ``SYSTEM_POWER_CAPABILITIES``. False on any other
    system and when the read fails. The answer is a property of the
    hardware, so it is read once: every status asks for it.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        powrprof = ctypes.WinDLL("powrprof")
        call = powrprof.CallNtPowerInformation
        call.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG]
        call.restype = ctypes.c_long
        caps = ctypes.create_string_buffer(_CAPABILITIES_SIZE)
        if call(_SYSTEM_POWER_CAPABILITIES, None, 0, caps, _CAPABILITIES_SIZE) != 0:
            return False
        return caps.raw[_AOAC_OFFSET] != 0
    except (OSError, AttributeError, ValueError):
        return False


# CallNtPowerInformation: the level of SYSTEM_POWER_CAPABILITIES, its size
# in bytes, and the offset of its AoAc byte.
_SYSTEM_POWER_CAPABILITIES = 4
_CAPABILITIES_SIZE = 76
_AOAC_OFFSET = 20
# POWER_REQUEST_TYPE.
_DISPLAY_REQUIRED = 0
_SYSTEM_REQUIRED = 1


class WindowsHold:
    """One Windows power request. ``screen`` keeps the display on as well."""

    def __init__(self, screen: bool) -> None:
        import ctypes
        from ctypes import wintypes

        class ReasonContext(ctypes.Structure):
            _fields_ = [
                ("Version", wintypes.ULONG),
                ("Flags", wintypes.DWORD),
                ("SimpleReasonString", wintypes.LPWSTR),
            ]

        self._ctypes = ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.PowerCreateRequest.restype = wintypes.HANDLE
        kernel32.PowerCreateRequest.argtypes = [ctypes.POINTER(ReasonContext)]
        for call in (kernel32.PowerSetRequest, kernel32.PowerClearRequest):
            call.restype = wintypes.BOOL
            call.argtypes = [wintypes.HANDLE, ctypes.c_int]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32 = kernel32
        # Version 0, POWER_REQUEST_CONTEXT_SIMPLE_STRING. `powercfg /requests` shows the text.
        context = ReasonContext(0, 0x1, "Jacked: Keep Awake is on")
        handle = kernel32.PowerCreateRequest(ctypes.byref(context))
        if not handle or handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = handle
        self._kinds = [_SYSTEM_REQUIRED] + ([_DISPLAY_REQUIRED] if screen else [])
        for kind in self._kinds:
            if not kernel32.PowerSetRequest(handle, kind):
                error = ctypes.WinError(ctypes.get_last_error())
                kernel32.CloseHandle(handle)
                self._handle = None
                raise error

    def alive(self) -> bool:
        return self._handle is not None

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        for kind in self._kinds:
            self._kernel32.PowerClearRequest(handle, kind)
        self._kernel32.CloseHandle(handle)


class MacHold:
    """One ``caffeinate`` process that holds off idle sleep while this process runs."""

    def __init__(self) -> None:
        self._process = subprocess.Popen(  # noqa: S603 - a fixed system program, no shell
            [_CAFFEINATE, "-i", "-w", str(os.getpid())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def alive(self) -> bool:
        return self._process.poll() is None

    def close(self) -> None:
        if self._process.poll() is not None:
            return
        self._process.terminate()
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()


def supported() -> bool:
    """True when jacked can keep this system awake."""
    return sys.platform == "win32" or (sys.platform == "darwin" and os.path.exists(_CAFFEINATE))


def open_hold(screen: bool):
    """Take the request of this system. Raises OSError when the system refuses."""
    if sys.platform == "win32":
        return WindowsHold(screen)
    return MacHold()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Keeper:
    """The one hold of a service process, and the stored state that outlives it.

    Every change goes through the lock. ``opener``, ``clock``, ``is_supported``
    and ``keeps_screen`` are arguments so that a test takes no real request.

    >>> class Store:
    ...     def __init__(self): self.values = {}
    ...     def get_setting(self, key): return self.values.get(key)
    ...     def set_setting(self, key, value): self.values[key] = value
    >>> class Hold:
    ...     opened = 0
    ...     def __init__(self, screen): Hold.opened += 1; self.open = True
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
    """

    def __init__(
        self,
        *,
        opener: Optional[Callable[[bool], Any]] = None,
        clock: Callable[[], datetime] = _utc_now,
        is_supported: Callable[[], bool] = supported,
        keeps_screen: Callable[[], bool] = modern_standby,
    ) -> None:
        self._opener = opener
        self._clock = clock
        self._is_supported = is_supported
        self._keeps_screen = keeps_screen
        self._lock = threading.RLock()
        self._hold: Any = None
        self._until: Optional[datetime] = None
        self._screen = False
        self._failed = False
        self._db: Any = None
        self._wake = threading.Event()
        self._watch: Optional[threading.Thread] = None

    def status(self) -> dict[str, Any]:
        """What every surface shows. ``active`` is true only while the system holds the request."""
        with self._lock:
            able = self._is_supported()
            active = self._hold is not None
            notes = [NOTE_LIMITS] if able else [NOT_SUPPORTED_TEXT]
            if able and (self._screen if active else self._keeps_screen()):
                notes.insert(0, NOTE_SCREEN)
            return {
                "supported": able,
                "active": active,
                "until": self._until.isoformat() if active and self._until else None,
                "screen_on": active and self._screen,
                "note": " ".join(notes),
                "error": FAILED_TEXT if self._failed else None,
                "max_minutes": MAX_MINUTES,
            }

    def turn_on(self, db, minutes: Optional[int]) -> dict[str, Any]:
        """Hold for ``minutes`` (1 to ``MAX_MINUTES``), or with no end for None. The new status."""
        if minutes is not None and not 1 <= minutes <= MAX_MINUTES:
            raise ValueError(f"minutes must be from 1 to {MAX_MINUTES}")
        with self._lock:
            until = None if minutes is None else self._clock() + timedelta(minutes=minutes)
            if self._take(until):
                self._store(db, FOREVER if until is None else until.isoformat())
            return self.status()

    def turn_off(self, db) -> dict[str, Any]:
        """Drop the hold and forget the stored state. The new status."""
        with self._lock:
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
            elif value:
                self._store(db, "")
            return self.status()

    def shutdown(self) -> None:
        """Drop the hold and keep the stored state (the service stops)."""
        with self._lock:
            self._release()

    def check(self) -> None:
        """Drop a hold whose time has passed, and take again a hold that the system lost."""
        with self._lock:
            if self._hold is None:
                return
            if self._until is not None and self._clock() >= self._until:
                logger.info("Keep Awake: the time has passed, the computer may sleep again")
                self._release()
                self._store(self._db, "")
            elif not self._hold.alive():
                logger.warning("Keep Awake: the system lost the request, taking it again")
                self._take(self._until)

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
                return False
            self._screen = screen
            logger.info("Keep Awake: on%s", ", the screen too" if screen else "")
        self._failed = False
        self._until = until
        self._start_watch()
        usage_events.bump()  # the menu bar reads its summary again within a second
        return True

    def _release(self) -> None:
        hold, self._hold = self._hold, None
        self._until = None
        self._screen = False
        self._wake.set()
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
        if self._db is None:
            return
        try:
            self._db.set_setting(SETTING_KEY, value)
        except Exception as exc:  # noqa: BLE001 - the hold still works until the service stops
            logger.warning("Keep Awake: the state was not stored (%s)", type(exc).__name__)

    def _start_watch(self) -> None:
        self._wake.set()  # a running watch reads the new time at once
        if self._watch is not None and self._watch.is_alive():
            return
        self._watch = threading.Thread(target=self._watch_loop, name="jacked-keep-awake", daemon=True)
        self._watch.start()

    def _watch_loop(self) -> None:
        """Run ``check`` at the end time and every ``CHECK_SECONDS``, by the wall clock.

        The wall clock, not a timer: a computer that slept anyway (a closed
        lid) wakes up past the end time, and the next check sees it.
        """
        while True:
            with self._lock:
                if self._hold is None:
                    self._watch = None
                    return
                self._wake.clear()
                left = CHECK_SECONDS
                if self._until is not None:
                    left = min(left, max((self._until - self._clock()).total_seconds(), 0.0))
            self._wake.wait(left)
            try:
                self.check()
            except Exception:  # noqa: BLE001 - the watch must not die with the hold open
                logger.exception("Keep Awake: the check failed")


# The keeper of this process. The app lifespan resumes it and shuts it down.
KEEPER = Keeper()
