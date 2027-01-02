"""The request that keeps this computer awake, on each operating system.

``jacked.service.keep_awake`` owns when a request is held. This module makes
the request:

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
"""

from __future__ import annotations

import functools
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from typing import Optional

logger = logging.getLogger(__name__)

_CAFFEINATE = "/usr/bin/caffeinate"


@functools.lru_cache(maxsize=1)
def _capabilities() -> Optional[bytes]:
    """``SYSTEM_POWER_CAPABILITIES`` of this Windows computer, or None when it does not read.

    The answer is a property of the hardware, so it is read once: every
    status asks for it.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        powrprof = ctypes.WinDLL("powrprof")
        call = powrprof.CallNtPowerInformation
        call.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG]
        call.restype = ctypes.c_long
        caps = ctypes.create_string_buffer(_CAPABILITIES_SIZE)
        status = call(_SYSTEM_POWER_CAPABILITIES, None, 0, caps, _CAPABILITIES_SIZE)
        if status != 0:
            logger.warning(
                "Keep Awake: the power capabilities did not read (status %#x), the screen and lid rules are off", status
            )
            return None
        return caps.raw
    except (OSError, AttributeError, ValueError) as exc:
        logger.warning(
            "Keep Awake: the power capabilities did not read (%s), the screen and lid rules are off", type(exc).__name__
        )
        return None


def modern_standby() -> bool:
    """True when this Windows computer sleeps by Modern Standby (S0 low power idle): ``AoAc``."""
    caps = _capabilities()
    return caps is not None and caps[_AOAC_OFFSET] != 0


def has_lid() -> bool:
    """True when the firmware of this Windows computer reports a lid switch: ``LidPresent``."""
    caps = _capabilities()
    return caps is not None and caps[_LID_OFFSET] != 0


# CTRL_CLOSE_EVENT (a closed console window): Windows ends the process as soon as
# its console handlers return. CTRL_LOGOFF_EVENT and CTRL_SHUTDOWN_EVENT end it
# the same way, and Windows sends those two only to a process that it runs as a
# service. At a sign-out it ends an interactive program, the tray too, with no event.
_CONSOLE_ENDS = frozenset({2, 5, 6})
# Windows keeps only the address of a handler, so this list keeps each one alive.
_console_handlers: list = []


def console_end_handler(callback: Callable[[], object]) -> Callable[[int], bool]:
    """The console handler that runs ``callback`` when Windows ends the process with no Python exit.

    A closed console window ends the process when its console handlers
    return, so no ``atexit`` handler runs. The handler answers False to every
    event, so the handlers that were registered before it (the stop of the
    service) still run. It does not see a sign-out or a shutdown of an
    interactive program: Windows sends no console event for those.

    >>> ran = []
    >>> handler = console_end_handler(lambda: ran.append("put back"))
    >>> [handler(event) for event in (0, 1, 2, 5, 6)], ran
    ([False, False, False, False, False], ['put back', 'put back', 'put back'])
    >>> console_end_handler(lambda: 1 / 0)(2)
    False
    """

    def handler(event: int) -> bool:
        if event in _CONSOLE_ENDS:
            try:
                callback()
            except Exception as exc:  # noqa: BLE001 - the process ends now, whatever failed here
                logger.warning("Keep Awake: the put-back at the console end failed (%s)", type(exc).__name__)
        return False

    return handler


def at_console_end(callback: Callable[[], object]) -> bool:
    """Give Windows ``console_end_handler(callback)``. True when Windows took it.

    Windows calls the newest handler first, and the handler of the service
    ends the chain. So call this after the service installed its own.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        routine = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(console_end_handler(callback))
        # Its own library object: the argument types set here do not change those of another caller.
        register = ctypes.WinDLL("kernel32").SetConsoleCtrlHandler
        register.argtypes = [type(routine), wintypes.BOOL]
        register.restype = wintypes.BOOL
        if not register(routine, True):
            logger.warning("Keep Awake: Windows did not take the console end handler")
            return False
        _console_handlers.append(routine)
        return True
    except (OSError, AttributeError, ValueError) as exc:
        logger.warning("Keep Awake: the console end handler was not installed (%s)", type(exc).__name__)
        return False


# CallNtPowerInformation: the level of SYSTEM_POWER_CAPABILITIES, its size
# in bytes, and the offsets of its LidPresent and AoAc bytes.
_SYSTEM_POWER_CAPABILITIES = 4
_CAPABILITIES_SIZE = 76
_LID_OFFSET = 2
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

    @property
    def exit_code(self) -> Optional[int]:
        """The exit code of ``caffeinate`` once it has ended, for the log."""
        return self._process.poll()

    def close(self) -> None:
        if self._process.poll() is not None:
            return
        self._process.terminate()
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()


def supported() -> bool:
    """True when jacked can keep this system awake.

    False in a dashboard that another app hosts (``jacked.hosted``): it has
    no tray, its API refuses the change and ``jacked awake`` stops there, so
    a hold that it took could not be turned off.
    """
    from jacked.hosted import is_hosted

    if is_hosted():
        return False
    return sys.platform == "win32" or (sys.platform == "darwin" and os.path.exists(_CAFFEINATE))


def open_hold(screen: bool):
    """Take the request of this system. Raises OSError when the system refuses."""
    if sys.platform == "win32":
        return WindowsHold(screen)
    return MacHold()
