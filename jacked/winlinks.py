"""Reach a folder behind a link that Windows refuses to follow for this process.

Windows' redirection guard makes a process refuse every junction that a
non-administrator made (WinError 448, "untrusted mount point"). Inno Setup
6.7 turns it on for an installer, every child process inherits it, and no
process can turn it off again. A Jacked service that the installer started
keeps it, and so does each service that one starts on an update.

The guard protects an elevated process from a link that a less trusted user
planted. Jacked runs as the user who made the link, so to read the link and
open its target directly crosses no boundary: without the guard, Windows
follows the same link. An elevated Jacked keeps the guard's answer.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)

_UNTRUSTED_MOUNT_POINT = 448
_MAX_HOPS = 40
_LONG_DRIVE_PREFIX = re.compile(r"^\\\\\?\\(?=[A-Za-z]:)")
_logged: set[tuple[str, str]] = set()


def is_blocked(path: str) -> bool:
    """True when Windows refuses to follow a link on the way to ``path``.

    >>> is_blocked(os.getcwd()), is_blocked(os.path.join(os.getcwd(), "no such folder"))
    (False, False)
    """
    try:
        os.stat(path)
    except OSError as exc:
        return getattr(exc, "winerror", None) == _UNTRUSTED_MOUNT_POINT
    return False


def follow_links(path: str) -> str | None:
    """The real folder of the absolute ``path``, found by reading each link, or None.

    ``os.path.realpath`` opens the target through the link, which is what the
    guard refuses. Never store the answer: an updater moves the link.
    """
    pending = list(reversed(Path(path).parts))
    here = pending.pop()
    hops = 0
    while pending:
        entry = os.path.join(here, pending.pop())
        try:
            target = _LONG_DRIVE_PREFIX.sub("", os.readlink(entry))
        except (OSError, ValueError):  # not a link, or not there: the last check decides
            here = entry
            continue
        hops += 1
        if hops > _MAX_HOPS:
            return None
        pending.extend(reversed(Path(os.path.normpath(os.path.join(here, target))).parts))
        here = pending.pop()
    return here if os.path.isdir(here) else None


def _is_elevated() -> bool:
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def _log_once(level: int, message: str, name: str) -> None:
    """One line for each process and CLI: each usage read looks its CLI up.

    Values-free: the path would carry the user's home folder.
    """
    if (message, name) not in _logged:
        _logged.add((message, name))
        logger.log(level, message, name)


def find_behind_blocked_link(name: str, folders: Iterable[str], filenames: Iterable[str]) -> str | None:
    """The first of ``filenames`` in a folder that Windows refuses to open for this process."""
    filenames = list(filenames)
    for folder in folders:
        if not os.path.isabs(folder) or not is_blocked(folder):
            continue
        if _is_elevated():
            _log_once(logging.WARNING, "Windows blocks a folder link on the way to %s, and this process is elevated", name)
            return None
        real = follow_links(folder)
        if real is None:
            _log_once(logging.WARNING, "Windows blocks a folder link on the way to %s, and its target was not found", name)
            continue
        for filename in filenames:
            path = os.path.join(real, filename)
            if os.path.isfile(path):
                _log_once(logging.INFO, "Reached %s behind a folder link that Windows blocks for this process", name)
                return path
    return None
