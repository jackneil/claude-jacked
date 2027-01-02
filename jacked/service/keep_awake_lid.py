"""A closed lid that does not put the laptop to sleep while Keep Awake is on.

The request of ``jacked.service.keep_awake_holds`` stops the sleep that
follows a time with no input. A closed lid is another matter: the system
sleeps because a setting says so, whatever a program requests.

- Windows: the setting is the lid close action of the power scheme. Its
  access list gives ordinary users write, so the service sets it to "Do
  nothing", for mains and for battery, and puts back what it found.
- macOS: not covered yet. The call that needs no administrator
  (``kPMSetClamshellSleepState``) is reported both to work and to fail on
  current systems, and the one that is known to work (``pmset
  disablesleep``) needs one. Until one of them is proven on a real MacBook,
  a closed lid puts a Mac to sleep, and the status says so.

The setting belongs to the computer and not to the process, so it outlives a
service that dies. Two rules follow:

- What this module found is stored before it writes, and ``restore`` runs at
  every end of the hold and when the service starts with no hold wanted.
- ``restore`` puts a value back only where the setting still is what this
  module wrote. A value that the user changed meanwhile stays.

More than one jacked server can run on a computer, each with its own keeper
over the same settings store, so one lock file lets only one of them cover or
restore at a time. Without it, one server can clear the stored values just
after another stored them, and the setting then stays at "Do nothing".
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Optional

from jacked.credentials.lease import REFUSAL_UNUSABLE, FileSwitchLease
from jacked.service.keep_awake_holds import has_lid

logger = logging.getLogger(__name__)

# The settings key of what the lid close action was before this module wrote
# it: {"<scheme>": [on mains, on battery]}, None for a side it did not change.
# The leading underscore keeps it out of the settings list and its route.
LID_KEY = "_keep_awake_lid_before"
# The lid close action "Do nothing". Windows lists three more: 1 sleep, 2 hibernate, 3 shut down.
DO_NOTHING = 0
_NOTHING = (DO_NOTHING, DO_NOTHING)
# The lock file, in the folder of the other service locks beside the settings
# database, and how long a cover or a restore waits for it, in seconds.
_LOCK_PATH = ("jacked-service-v2", "keep-awake-lid.lock")
_LOCK_WAIT = 3.0

# What a closed lid does while Keep Awake is on.
AWAKE = "awake"  # the computer goes on
SLEEPS = "sleeps"  # the computer sleeps anyway
NO_LID = "none"  # no lid, or a system where jacked does not know

_SUB_BUTTONS = uuid.UUID("4f971e89-eebd-4455-a8de-9e59040e7347")
_LID_ACTION = uuid.UUID("5ca83367-6e45-459f-a27b-476b1d01c936")


class WindowsLid:
    """The lid close action of the Windows power schemes, through ``powrprof``.

    A scheme is the text of its GUID. Every call raises OSError with the
    Windows status as ``errno`` when the system refuses. Status 2 (no such
    scheme) is ``FileNotFoundError``, because Python maps errno 2 to it.
    """

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._guid = ctypes.c_byte * 16
        self._dword = wintypes.DWORD
        guid_p = ctypes.POINTER(self._guid)
        powrprof = ctypes.WinDLL("powrprof")
        powrprof.PowerGetActiveScheme.argtypes = [wintypes.HKEY, ctypes.POINTER(guid_p)]
        for name in ("PowerReadACValueIndex", "PowerReadDCValueIndex"):
            getattr(powrprof, name).argtypes = [wintypes.HKEY, guid_p, guid_p, guid_p, ctypes.POINTER(wintypes.DWORD)]
        for name in ("PowerWriteACValueIndex", "PowerWriteDCValueIndex"):
            getattr(powrprof, name).argtypes = [wintypes.HKEY, guid_p, guid_p, guid_p, wintypes.DWORD]
        powrprof.PowerSetActiveScheme.argtypes = [wintypes.HKEY, guid_p]
        for name in (
            "PowerGetActiveScheme",
            "PowerReadACValueIndex",
            "PowerReadDCValueIndex",
            "PowerWriteACValueIndex",
            "PowerWriteDCValueIndex",
            "PowerSetActiveScheme",
        ):
            getattr(powrprof, name).restype = wintypes.DWORD
        self._powrprof = powrprof
        self._local_free = ctypes.WinDLL("kernel32").LocalFree
        self._local_free.argtypes = [ctypes.c_void_p]

    def _pack(self, value: uuid.UUID):
        return self._guid.from_buffer_copy(value.bytes_le)

    def _setting(self, scheme: str) -> tuple[Any, Any, Any]:
        return self._pack(uuid.UUID(scheme)), self._pack(_SUB_BUTTONS), self._pack(_LID_ACTION)

    @staticmethod
    def _check(status: int, what: str) -> None:
        if status != 0:
            raise OSError(status, f"Windows refused to {what} the lid close action")

    def active(self) -> str:
        """The power scheme in use."""
        found = self._ctypes.POINTER(self._guid)()
        self._check(self._powrprof.PowerGetActiveScheme(None, self._ctypes.byref(found)), "find the scheme of")
        try:
            return str(uuid.UUID(bytes_le=bytes(found.contents)))
        finally:
            self._local_free(found)

    def read(self, scheme: str) -> tuple[int, int]:
        """The lid close action of ``scheme``: ``(on mains, on battery)``."""
        values = []
        for name in ("PowerReadACValueIndex", "PowerReadDCValueIndex"):
            value = self._dword()
            status = getattr(self._powrprof, name)(None, *self._setting(scheme), self._ctypes.byref(value))
            self._check(status, "read")
            values.append(int(value.value))
        return values[0], values[1]

    def write(self, scheme: str, mains: Optional[int], battery: Optional[int]) -> None:
        """Set the lid close action of ``scheme``. None leaves that side as it is."""
        for name, value in (("PowerWriteACValueIndex", mains), ("PowerWriteDCValueIndex", battery)):
            if value is not None:
                self._check(getattr(self._powrprof, name)(None, *self._setting(scheme), value), "write")

    def apply(self, scheme: str) -> None:
        """Make Windows use the written values now. Only for the scheme in use: it selects ``scheme``."""
        self._check(self._powrprof.PowerSetActiveScheme(None, self._pack(uuid.UUID(scheme))), "apply")


def system_backend() -> Any:
    """The lid setting of this computer, or None where jacked does not change one."""
    if sys.platform == "win32" and has_lid():
        return WindowsLid()
    return None


def _without_backend() -> str:
    # A Mac is not covered. A Windows laptop whose lid setting is out of reach still has its lid.
    if sys.platform == "darwin" or (sys.platform == "win32" and has_lid()):
        return SLEEPS
    return NO_LID


def _is_action(value: object) -> bool:
    """True for a lid close action to put back: a whole number of Windows other than "Do nothing".

    ``cover`` stores by this rule and ``_load`` reads by it, so a value that is
    stored is never refused at the restore. True and 1.0 are equal to 1 and
    are not values that this module writes.

    >>> [_is_action(value) for value in (1, 3, 7, 0, -1, True, 1.0, "1", None)]
    [True, True, True, False, False, False, False, False, False]
    """
    return type(value) is int and 0 < value <= 0xFFFFFFFF


def _load(db) -> dict[str, list[Optional[int]]]:
    """The stored values. Anything that this module did not write is left out.

    >>> class Store:
    ...     def __init__(self, text): self.text = text
    ...     def get_setting(self, key): return self.text
    >>> _load(Store('{"a": [1, null], "b": [true, 1], "c": [1], "d": "x", "e": [0, 1]}'))
    {'a': [1, None]}
    >>> _load(Store("not json")), _load(Store("[1]")), _load(Store(None))
    ({}, {}, {})
    """
    try:
        stored = json.loads(db.get_setting(LID_KEY) or "{}")
    except ValueError:
        return {}
    if not isinstance(stored, dict):
        return {}
    known: dict[str, list[Optional[int]]] = {}
    for scheme, sides in stored.items():
        if isinstance(sides, list) and len(sides) == 2 and all(side is None or _is_action(side) for side in sides):
            known[str(scheme)] = list(sides)
    return known


def _save(db, before: dict[str, list[Optional[int]]]) -> None:
    db.set_setting(LID_KEY, json.dumps(before, sort_keys=True) if before else "")


@contextlib.contextmanager
def _only_one(db) -> Iterator[Optional[str]]:
    """Hold the lock of the lid setting. Gives None when it is held, and else why it is not.

    The reason is a ``REFUSAL_*`` of the lease: another jacked server kept the
    lock for ``_LOCK_WAIT``, or the lock file does not open, and then no wait
    helps. A store with no file (a test, a memory database) is not shared
    with another process, so it needs no lock.
    """
    path = getattr(db, "db_path", None)
    if not isinstance(path, (str, os.PathLike)) or str(path) == ":memory:":
        yield None
        return
    lease = FileSwitchLease(Path(path).parent.joinpath(*_LOCK_PATH))
    deadline = time.monotonic() + _LOCK_WAIT
    while True:
        with lease.acquire() as held:
            if held:
                yield None
                return
        if lease.refusal == REFUSAL_UNUSABLE or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    yield lease.refusal


class LidCover:
    """Make a closed lid do nothing, and put back what it did before.

    ``backend`` gives the lid setting of the system or None; it is called
    once, at the first use. ``without`` is what a closed lid does on a system
    with no backend.

    >>> class Store:
    ...     def __init__(self): self.values = {}
    ...     def get_setting(self, key): return self.values.get(key)
    ...     def set_setting(self, key, value): self.values[key] = value
    >>> class Lid:
    ...     def __init__(self):
    ...         self.schemes = {"a": [1, 2], "b": [1, 1]}; self.using = "a"; self.applied = []; self.broken = False
    ...     def active(self): return self.using
    ...     def read(self, scheme):
    ...         if scheme not in self.schemes: raise FileNotFoundError(2, "no such scheme")
    ...         return tuple(self.schemes[scheme])
    ...     def write(self, scheme, mains, battery):
    ...         for side, value in enumerate((mains, battery)):
    ...             if value is not None: self.schemes[scheme][side] = value
    ...     def apply(self, scheme):
    ...         if self.broken: raise OSError(5, "refused")
    ...         self.applied.append(scheme)
    >>> lid, store = Lid(), Store()
    >>> cover = LidCover(lambda: lid)
    >>> cover.kind(), cover.cover(store), lid.schemes["a"], store.values[LID_KEY]
    ('awake', True, [0, 0], '{"a": [1, 2]}')

    A second cover (the next check, another jacked server) keeps the stored values:

    >>> cover.cover(store), store.values[LID_KEY]
    (True, '{"a": [1, 2]}')

    The user selects another scheme during the hold. The next check covers it too,
    and the end puts both back, and selects neither:

    >>> lid.using = "b"; cover.cover(store), lid.schemes["b"], store.values[LID_KEY]
    (True, [0, 0], '{"a": [1, 2], "b": [1, 1]}')
    >>> lid.applied = []; cover.restore(store); lid.schemes, lid.applied, store.values[LID_KEY]
    ({'a': [1, 2], 'b': [1, 1]}, ['b'], '')

    A side that the user changed during the hold stays as they set it:

    >>> _ = cover.cover(store); lid.schemes["b"][0] = 3; cover.restore(store); lid.schemes["b"]
    [3, 1]

    A lid that already does nothing is not touched, and nothing is stored:

    >>> lid.schemes["b"] = [0, 0]; cover.cover(store), store.values[LID_KEY]; cover.restore(store); lid.schemes["b"]
    (True, '')
    [0, 0]

    A scheme that was deleted during the hold is forgotten:

    >>> lid.schemes["b"] = [1, 1]; _ = cover.cover(store); del lid.schemes["b"]; lid.using = "a"
    >>> cover.restore(store); store.values[LID_KEY]
    ''

    Windows uses a written value only after the apply. An apply that failed is
    tried again at the next check, and until then the cover says no:

    >>> lid.broken = True; cover.cover(store), lid.schemes["a"]
    (False, [0, 0])
    >>> lid.broken = False; lid.applied = []; cover.cover(store), lid.applied
    (True, ['a'])
    >>> cover.restore(store); lid.schemes["a"], store.values[LID_KEY]
    ([1, 2], '')

    With no store nothing is written, because nothing could put it back:

    >>> cover.cover(None), lid.schemes["a"]
    (False, [1, 2])

    A system with no backend covers nothing:

    >>> none = LidCover(lambda: None, without=SLEEPS)
    >>> none.kind(), none.cover(store), none.restore(store)
    ('sleeps', False, None)
    """

    def __init__(self, backend: Callable[[], Any] = system_backend, *, without: Optional[str] = None) -> None:
        self._make = backend
        self._without = without
        self._backend: Any = None
        self._made = False
        # The schemes that need no more work from this process: written and applied, or left as the user had them.
        self._settled: set[str] = set()
        # A scheme whose value the system kept after a write that it took, with that value.
        # It is not stored and written again at every check while it reads the same.
        self._refused: dict[str, tuple[int, int]] = {}
        self._said = ""  # the outcome that the log has: the check runs every 30 seconds

    def _say(self, outcome: str, level: int, message: str, *args: object) -> None:
        """Log ``message``, unless the last line of this cover said the same ``outcome``."""
        if outcome != self._said:
            self._said = outcome
            logger.log(level, message, *args)

    def _get(self) -> Any:
        if not self._made:
            self._made = True
            try:
                self._backend = self._make()
            except Exception as exc:  # noqa: BLE001 - OSError from the system, a missing library
                logger.warning("Keep Awake: the lid setting is out of reach (%s)", type(exc).__name__)
        return self._backend

    def kind(self) -> str:
        """What a closed lid does while Keep Awake is on and the cover works: AWAKE, SLEEPS or NO_LID."""
        if self._get() is not None:
            return AWAKE
        return self._without if self._without is not None else _without_backend()

    def cover(self, db) -> bool:
        """Make a closed lid do nothing in the scheme in use. True when a closed lid no longer sleeps."""
        backend = self._get()
        if backend is None or db is None:
            return False
        with _only_one(db) as refusal:
            if refusal:
                self._say(
                    "locked " + refusal,
                    logging.WARNING,
                    "Keep Awake: the lock of the lid setting is not free (%s), the next check tries again",
                    refusal,
                )
                return False
            return self._cover(backend, db)

    def _cover(self, backend, db) -> bool:
        found = None
        try:
            scheme = backend.active()
            found = backend.read(scheme)
            if found == _NOTHING and scheme in self._settled:
                return True
            if self._refused.get(scheme) == found:
                return False
            before = _load(db)
            if found != _NOTHING:
                self._settled.discard(scheme)
                kept = before.get(scheme, [None, None])
                # A side that is not "Do nothing" now is what the user wants after the hold.
                before[scheme] = [now if _is_action(now) else old for now, old in zip(found, kept)]
                _save(db, before)  # before the write: a value that is not stored cannot be put back
                backend.write(scheme, DO_NOTHING, DO_NOTHING)
            if scheme in before:
                # Also when it read "Do nothing": an earlier apply failed, or a process died before it.
                backend.apply(scheme)
            covered = backend.read(scheme) == _NOTHING
        except Exception as exc:  # noqa: BLE001 - OSError from the system or the settings store
            self._say(
                "failed " + type(exc).__name__,
                logging.WARNING,
                "Keep Awake: the lid close action did not change (%s, status %s), a closed lid still sleeps",
                type(exc).__name__,
                exc.errno if isinstance(exc, OSError) else None,
            )
            return False
        if not covered:
            # Only a value that the system kept. A write that raised is tried again at the next check.
            self._refused[scheme] = found
            self._say(
                "kept",
                logging.WARNING,
                "Keep Awake: Windows kept the lid close action (a policy may set it), a closed lid still sleeps",
            )
            return False
        self._settled.add(scheme)
        self._refused.pop(scheme, None)
        if found != _NOTHING:
            self._say(
                "covered " + scheme,
                logging.INFO,
                "Keep Awake: a closed lid does nothing now (it was %s on mains, %s on battery)",
                *found,
            )
        return True

    def restore(self, db) -> None:
        """Put back every lid close action that ``cover`` changed and that still is "Do nothing"."""
        backend = self._get()
        if backend is None or db is None:
            return
        with _only_one(db) as refusal:
            if refusal:
                # Still put it back: a lid that stays at "Do nothing" is the worse of the two faults.
                # The stored values stay: the holder of the lock may have stored them a moment ago.
                logger.warning(
                    "Keep Awake: the lock of the lid setting is not free (%s), putting the lid back anyway", refusal
                )
            self._restore(backend, db, forget=refusal is None)

    def _restore(self, backend, db, *, forget: bool) -> None:
        self._settled.clear()
        self._refused.clear()
        self._said = ""
        try:
            before = _load(db)
            if not before:
                return
            using = backend.active()
        except Exception as exc:  # noqa: BLE001 - the next service start tries again
            logger.warning("Keep Awake: the lid close action was not put back (%s)", type(exc).__name__)
            return
        left: dict[str, list[Optional[int]]] = {}
        for scheme, sides in before.items():
            try:
                found = backend.read(scheme)
                back = [old if old is not None and now == DO_NOTHING else None for old, now in zip(sides, found)]
                if any(value is not None for value in back):
                    backend.write(scheme, back[0], back[1])
                if scheme == using:
                    backend.apply(scheme)  # also with nothing to write: an earlier apply may have failed
            except (FileNotFoundError, ValueError):
                continue  # the scheme is gone, or its name is not one: its values go with it
            except Exception as exc:  # noqa: BLE001 - kept, so the next end or start tries again
                left[scheme] = sides
                logger.warning(
                    "Keep Awake: the lid close action of one scheme was not put back (%s, status %s)",
                    type(exc).__name__,
                    exc.errno if isinstance(exc, OSError) else None,
                )
        try:
            if forget:
                _save(db, left)
        except Exception as exc:  # noqa: BLE001 - a second restore finds "Do nothing" gone and writes nothing
            logger.warning("Keep Awake: the stored lid close action was not cleared (%s)", type(exc).__name__)
        if not left:
            logger.info("Keep Awake: the lid close action is back to what it was")


# No cover: for a keeper that takes no real request (a test).
NONE = LidCover(lambda: None, without=NO_LID)
# The cover of this computer.
SYSTEM = LidCover()
