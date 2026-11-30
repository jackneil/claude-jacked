"""The files that carry the update status: the JSON record and its page mirror.

The tray opens the update page as a local file (``update_bootstrap.html``)
because the service stops moments after the click. While the update replaces
the service, nothing answers ``/api/update/status``, so the page had no way
to show the phases that the update was writing: install, preflight, settings
migration and the service start all ran behind a frozen "restarting" line.

Each status write therefore also writes a sibling script, the page mirror.
The local page loads it through a script tag (a ``file://`` page may load a
``file://`` script, but it may not fetch a ``file://`` JSON file), so the
phases stay visible while no server answers. The mirror calls the page's
callback with the fields the page draws and the phase labels from
``update_phases``, the one source of the phase names.

The page and the mirror must sit in the same folder (the page loads the
mirror by its bare name), so the tray takes the page path from
``progress_page_path``. The callback name and the payload keys are a contract
between builds: the page that an older tray wrote reads the mirror that the
newer build writes after the package step. Never rename them; add keys only.

The record is the authority. The mirror is best effort: a failed mirror write
logs one WARNING and never fails the status write.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from jacked.atomic_io import _describe_refusal, atomic_write_text
from jacked.service.update_phases import PHASES

logger = logging.getLogger(__name__)

# The global function the mirror calls. update_bootstrap.html defines it;
# tests/unit/service/test_update_phases.py pins both names.
PAGE_MIRROR_CALLBACK = "__jackedUpdateStatus"

# The record fields the page draws. The rest (the log path, the updater's pid
# and creation identity) stays in the record: any local HTML file can load
# the mirror, and it has no use for them.
_PAGE_FIELDS = (
    "started_at", "from_version", "to_version", "overall",
    "error", "recovery", "note", "failed_at",
)
_PAGE_PHASE_FIELDS = ("name", "status", "started_at", "finished_at")

# How long a write that ends the update may wait for a reader to let go of
# the mirror (Windows refuses a replace while the browser reads the file). No
# later write heals a lost last write, so it gets a retry; an in-progress
# write never waits, because the next step writes again.
_FINAL_WRITE_RETRY_SECONDS = 0.5


def page_mirror_path(path: Path) -> Path:
    """Return the page mirror of the status file ``path``.

    >>> page_mirror_path(Path("jacked-update-status.json")).name
    'jacked-update-status.js'
    """
    return path.with_suffix(".js")


def progress_page_path(path: Path) -> Path:
    """Return the update page that reads the mirror of the status file ``path``.

    >>> progress_page_path(Path("jacked-update-status.json")).name
    'jacked-update-progress.html'
    """
    return path.with_name("jacked-update-progress.html")


def page_mirror_text(data: dict) -> str:
    """Return the page mirror script for the status record ``data``.

    The script hands the page the fields it draws, the phase labels and the
    time of the write. A page that does not define the callback ignores it.

    >>> text = page_mirror_text({"overall": "in_progress", "phases": [],
    ...                          "log_path": "/home/u/.claude/x.log"})
    >>> text.startswith("window.__jackedUpdateStatus && window.__jackedUpdateStatus(")
    True
    >>> payload = json.loads(text[text.index("(") + 1 : text.rindex(")")])
    >>> payload["status"]["overall"], payload["phases"][0]["name"]
    ('in_progress', 'waiting_for_parent')
    >>> "log_path" in payload["status"]
    False
    >>> [p["name"] for p in payload["phases"] if p["optional"]]
    ['rolling_back']
    """
    status = {key: data.get(key) for key in _PAGE_FIELDS}
    status["phases"] = [
        {key: entry.get(key) for key in _PAGE_PHASE_FIELDS}
        for entry in data.get("phases") or []
        if isinstance(entry, dict)
    ]
    payload = {
        "status": status,
        "phases": [
            {
                "name": phase["name"],
                "label": phase["label"],
                "optional": bool(phase.get("optional")),
            }
            for phase in PHASES
        ],
        "written_at": datetime.now(timezone.utc).isoformat(),
    }
    call = f"window.{PAGE_MIRROR_CALLBACK}"
    return f"{call} && {call}({json.dumps(payload)});\n"


def write_status_files(path: Path, data: dict) -> None:
    """Write the status record ``data`` to ``path``, then its page mirror.

    A failure to write the record raises, as before. A failure to write the
    mirror logs one WARNING (the CLI steps log only warnings) and returns.
    TypeError is caught too: an older atomic_io already loaded in the same
    process has no ``retry_budget``.
    """
    atomic_write_text(path, json.dumps(data, indent=2))
    final = data.get("overall") != "in_progress"
    try:
        atomic_write_text(
            page_mirror_path(path),
            page_mirror_text(data),
            retry_budget=_FINAL_WRITE_RETRY_SECONDS if final else 0,
        )
    except OSError as exc:
        # Class and error code only: the exception text can hold the path.
        logger.warning("Could not write the update page mirror: %s", _describe_refusal(exc))
    except (TypeError, ValueError) as exc:
        logger.warning("Could not write the update page mirror: %s", type(exc).__name__)


def remove_status_files(path: Path) -> None:
    """Delete the status record ``path`` and its page mirror. Best effort."""
    for target in (path, page_mirror_path(path)):
        try:
            target.unlink()
        except OSError:
            pass
