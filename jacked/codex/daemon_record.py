"""Which Codex daemon process holds a login that jacked has replaced (#516).

``account/read`` gives an email. Two logins can share one (a new sign-in of
the same account, or one person in two workspaces), so the email cannot say
whether a daemon read the login that is on disk now. The process can: a
daemon that ran while jacked replaced ``auth.json`` holds the old login until
that process is gone. jacked remembers that process, by the pid and the start
time in Codex's own pid file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from jacked.regular_file import read_regular

# One remembered process: the service handles one Codex home.
_KEY = "codex_daemon_stale_login"
_PID_FILE_LIMIT = 64 * 1024


def daemon_record(home: Path) -> Optional[dict]:
    """The process in the daemon's pid file, or None when no file names one.

    >>> import tempfile
    >>> home = Path(tempfile.mkdtemp())
    >>> daemon_record(home) is None
    True
    >>> (home / "app-server-daemon").mkdir()
    >>> _ = (home / "app-server-daemon" / "daemon.pid").write_text('{"pid": 7, "processStartTime": "t1"}')
    >>> daemon_record(home)
    {'pid': 7, 'start': 't1'}
    >>> _ = (home / "app-server-daemon" / "daemon.pid").write_text('{"pid": true}')
    >>> daemon_record(home) is None
    True
    """
    try:
        data = json.loads(read_regular(home / "app-server-daemon" / "daemon.pid", _PID_FILE_LIMIT))
        pid = data.get("pid")
    except (OSError, ValueError, AttributeError):
        return None
    if isinstance(pid, bool) or not isinstance(pid, int):
        return None
    return {"pid": pid, "start": str(data.get("processStartTime") or "")}


def is_alive(record: Optional[dict]) -> bool:
    """True when the process of ``record`` runs."""
    from jacked.service.process import is_process_alive

    return bool(record) and is_process_alive(record["pid"])


def mark_stale(db, home: Path, record: Optional[dict]) -> None:
    """Remember that jacked replaced the login while this daemon process ran."""
    if db is not None and record:
        db.set_setting(_KEY, json.dumps({"home": str(home), **record}))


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
    """
    if db is None or not record:
        return False
    try:
        saved = json.loads(db.get_setting(_KEY) or "null")
    except ValueError:
        return False
    return saved == {"home": str(home), **record}
