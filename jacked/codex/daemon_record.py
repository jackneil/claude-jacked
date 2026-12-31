"""Which Codex daemon process holds a login that jacked has replaced (#516).

``account/read`` gives an email. Two logins can share one (a new sign-in of
the same account, or one person in two workspaces), so the email cannot say
whether a daemon read the login that is on disk now. The process can: a
daemon that ran while jacked replaced ``auth.json`` holds the old login until
that process is gone. jacked remembers that process, by the pid and the start
time in Codex's own pid file.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Optional

from jacked.regular_file import read_regular

# One remembered process: the service handles one Codex home. The leading
# underscore keeps the key out of the settings list and away from the generic
# settings route: it decides what a switch reports.
_KEY = "_codex_daemon_stale_login"
_PID_FILE_LIMIT = 64 * 1024
# Codex 0.180 names the file by install kind: a managed standalone install
# under CODEX_HOME writes the second name.
_PID_FILES = ("daemon.pid", "app-server.pid")


def daemon_record(home: Path) -> Optional[dict]:
    """The process in the daemon's pid file, or None when no file names one.

    >>> import tempfile
    >>> home = Path(tempfile.mkdtemp())
    >>> daemon_record(home) is None
    True
    >>> (home / "app-server-daemon").mkdir()
    >>> _ = (home / "app-server-daemon" / "app-server.pid").write_text('{"pid": 9, "processStartTime": "t0"}')
    >>> daemon_record(home)
    {'pid': 9, 'start': 't0'}
    >>> _ = (home / "app-server-daemon" / "daemon.pid").write_text('{"pid": 7, "processStartTime": "t1"}')
    >>> daemon_record(home)
    {'pid': 7, 'start': 't1'}
    >>> _ = (home / "app-server-daemon" / "daemon.pid").write_text('{"pid": true}')
    >>> daemon_record(home)
    {'pid': 9, 'start': 't0'}
    """
    for name in _PID_FILES:
        try:
            data = json.loads(read_regular(home / "app-server-daemon" / name, _PID_FILE_LIMIT))
            pid = data.get("pid")
        except (OSError, ValueError, AttributeError, RecursionError):
            continue
        if isinstance(pid, int) and not isinstance(pid, bool):
            return {"pid": pid, "start": str(data.get("processStartTime") or "")}
    return None


def is_alive(record: Optional[dict]) -> bool:
    """True when the process of ``record`` runs."""
    from jacked.service.process import is_process_alive

    return bool(record) and is_process_alive(record["pid"])


def _mark(home: Path, record: dict) -> str:
    """What is saved for one process: a digest, so no path of the machine is stored."""
    text = json.dumps([str(home), record["pid"], record["start"]])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def mark_stale(db, home: Path, record: Optional[dict]) -> None:
    """Remember that jacked replaced the login while this daemon process ran."""
    if db is not None and record:
        db.set_setting(_KEY, _mark(home, record))


def is_marked_stale(db, home: Path, record: Optional[dict]) -> bool:
    """True when ``record`` is the process that ran when jacked replaced the login.

    >>> from jacked.web.database import Database
    >>> db, home, proc = Database(":memory:"), Path("h"), {"pid": 7, "start": "t1"}
    >>> is_marked_stale(db, home, proc)
    False
    >>> mark_stale(db, home, proc)
    >>> is_marked_stale(db, home, proc), is_marked_stale(db, home, {"pid": 7, "start": "t2"})
    (True, False)
    >>> is_marked_stale(db, home, None), is_marked_stale(None, home, proc)
    (False, False)
    >>> db.list_settings()
    []
    """
    if db is None or not record:
        return False
    return db.get_setting(_KEY) == _mark(home, record)
