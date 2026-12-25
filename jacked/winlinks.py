"""Reach a folder behind a link that Windows refuses to follow for this process.

Windows' redirection guard makes a process refuse every junction that a
non-administrator made (WinError 448, "untrusted mount point"). Inno Setup
6.7 turns it on for an installer, every child process inherits it, and no
process can turn it off again. A Jacked service that the installer started
keeps it, and so does each service that one starts on an update.

The guard protects an elevated process from a link that a less trusted user
planted. Jacked runs as the user who made the link, so to read the link and
open its target directly crosses no boundary: without the guard, Windows
follows the same link.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_UNTRUSTED_MOUNT_POINT = 448
_MAX_HOPS = 40
_LONG_DRIVE_PREFIX = re.compile(r"^\\\\\?\\(?=[A-Za-z]:)")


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
        except OSError:  # not a link, or not there: the last check decides
            here = entry
            continue
        hops += 1
        if hops > _MAX_HOPS:
            return None
        pending.extend(reversed(Path(os.path.normpath(os.path.join(here, target))).parts))
        here = pending.pop()
    return here if os.path.isdir(here) else None
