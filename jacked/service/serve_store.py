"""The raw TCP forward to the service port that a check found, on disk.

``jacked.service.serve_forward`` stores a seen forward here, so a restart
with a CLI that still fails does not fail open. Each port has its own file,
so two jacked servers on one jacked home (the tray and ``jacked webux``)
never erase the record of the other.

Only a seen forward writes a file, so a file that is present is evidence of
a forward. Only a missing file is "no record". A file that does not read,
a link, a file that is not a regular file, or a shape that jacked does not
write loads as a forward with no off commands (fail closed), until a check
reads the config and writes or removes the file.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

STORE_VERSION = 1

# The only off commands that ``serve_config.forwarded_ports`` makes. A stored
# command of another shape is dropped: the card and the log show these to the
# owner as commands to run.
_OFF_COMMAND = re.compile(r"tailscale serve (--service=<service> )?--(tcp|tls-terminated-tcp)=([0-9]+|<port>) off")

# open() flags: never follow a link, never wait for a FIFO writer.
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def _default_store_path() -> Path:
    from jacked.memory.vault import jacked_home

    return jacked_home() / ".claude" / "jacked-serve-forward.json"


def _read_regular_file(path: Path) -> bytes:
    """The bytes of ``path``, only when it is a regular file (not a link, a FIFO or a device)."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError("not a regular file")
    with open(os.open(path, _OPEN_FLAGS), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("not a regular file")
        return handle.read()


def _parse(data, port: int) -> tuple[dict, int]:
    """The fix in a stored record, and how many off commands were dropped.

    Raises ``ValueError`` for a shape that jacked does not write.

    >>> _parse({"version": 1, "port": 8321, "off": ["rm -rf ~"], "foreground": False, "by_name": False}, 8321)
    ({'off': (), 'foreground': False, 'by_name': False}, 1)
    """
    if not isinstance(data, dict) or data.get("version") != STORE_VERSION:
        raise ValueError("not a stored record of this version")
    off, foreground, by_name = data.get("off"), data.get("foreground"), data.get("by_name")
    if type(data.get("port")) is not int or data["port"] != port:
        raise ValueError("not a record of this port")
    if not isinstance(off, list) or not all(isinstance(command, str) for command in off):
        raise ValueError("off is not a list of text")
    userspace = data.get("userspace", False)  # a record of an older jacked has no such key
    if not all(isinstance(flag, bool) for flag in (foreground, by_name, userspace)):
        raise ValueError("a flag is not a bool")
    kept = tuple(command for command in off if _OFF_COMMAND.fullmatch(command))
    fix = {"off": kept, "foreground": foreground, "by_name": by_name}
    return ({**fix, "userspace": True} if userspace else fix), len(off) - len(kept)


# The record of a store that does not read: a forward with no off commands.
UNREADABLE = {"off": (), "foreground": False, "by_name": False, "unreadable": True}


class SeenStore:
    """The raw TCP forward to the service port that a check found, on disk.

    A restart reads it, so a restart with a CLI that still fails does not
    fail open. A file holds one port and its fix only (no host names).
    ``path`` gives the base path. The file of a port is next to it, with the
    port in its name.
    """

    def __init__(self, path: Callable[[], Path] = _default_store_path) -> None:
        self._path = path
        self._save_failing = False

    def file(self, port: int) -> Path:
        """The file that holds the record of ``port``."""
        base = self._path()
        return base.with_name(f"{base.stem}-{port}{base.suffix}")

    def load(self, port: int) -> dict | None:
        """The stored fix of ``port``, or None when no file exists. This call never raises.

        A record that does not read gives a copy of :data:`UNREADABLE` (fail closed).
        A record that held a dropped off command has ``"rewrite": True``, so the
        next good read writes the file again (ruling R3-h).
        """
        try:
            data = json.loads(_read_regular_file(self.file(port)).decode("utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            return None
        except Exception as exc:  # noqa: BLE001 - any store content fails closed
            return self._unreadable(port, type(exc).__name__)
        try:
            fix, dropped = _parse(data, port)
        except ValueError:
            return self._unreadable(port, "a shape that jacked does not write")
        if dropped:
            logger.warning("Dropped %d stored off command(s) that jacked does not write.", dropped)
            fix["rewrite"] = True
        return fix

    def _unreadable(self, port: int, cause: str) -> dict:
        logger.warning(
            "Could not read the stored tailscale serve state (%s). jacked counts a raw TCP "
            "forward to port %d until a check reads the config.",
            cause,
            port,
        )
        return dict(UNREADABLE)

    def save(self, port: int, fix: dict | None) -> bool:
        """Store the forward to ``port``, or remove its file when ``fix`` is None.

        It gives True when the disk holds the new state. A failure logs one
        WARNING until a save works again.
        """
        from jacked import atomic_io

        path = self.file(port)
        try:
            if fix is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                record = {
                    "version": STORE_VERSION,
                    "port": port,
                    "off": list(fix["off"]),
                    "foreground": bool(fix["foreground"]),
                    "by_name": bool(fix["by_name"]),
                }
                if fix.get("userspace"):
                    record["userspace"] = True  # tailscaled in userspace-networking mode (review V1)
                atomic_io.atomic_write_text(path, json.dumps(record, indent=2) + "\n")
        except OSError as exc:
            if not self._save_failing:
                logger.warning(
                    "Could not store the tailscale serve state (%s). jacked tries again at the next check.",
                    type(exc).__name__,
                )
            self._save_failing = True
            return False
        self._save_failing = False
        return True
