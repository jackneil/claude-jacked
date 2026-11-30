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
callback with the record and the phase labels from ``update_phases``, the one
source of the phase names.

The record is the authority. The mirror is best effort: it never waits for a
file that a reader holds open, and a failed mirror write never fails the
status write. The page then shows the previous step until the next write.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from jacked.atomic_io import atomic_write_text
from jacked.service.update_phases import PHASES

logger = logging.getLogger(__name__)

# The global function the mirror calls. update_bootstrap.html defines it; a
# test pins the two names together.
PAGE_MIRROR_CALLBACK = "__jackedUpdateStatus"


def page_mirror_path(path: Path) -> Path:
    """Return the page mirror of the status file ``path``.

    >>> page_mirror_path(Path("jacked-update-status.json")).name
    'jacked-update-status.js'
    """
    return path.with_suffix(".js")


def page_mirror_text(data: dict) -> str:
    """Return the page mirror script for the status record ``data``.

    The script hands the page the record, the phase labels and the time of
    the write. A page that does not define the callback ignores the script.

    >>> text = page_mirror_text({"overall": "in_progress", "phases": []})
    >>> text.startswith("window.__jackedUpdateStatus && window.__jackedUpdateStatus(")
    True
    >>> payload = json.loads(text[text.index("(") + 1 : text.rindex(")")])
    >>> payload["status"]["overall"], payload["phases"][0]["name"]
    ('in_progress', 'waiting_for_parent')
    >>> [p["name"] for p in payload["phases"] if p["optional"]]
    ['rolling_back']
    """
    payload = {
        "status": data,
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
    mirror logs one DEBUG line and returns.
    """
    atomic_write_text(path, json.dumps(data, indent=2))
    try:
        atomic_write_text(page_mirror_path(path), page_mirror_text(data), retry_budget=0)
    except (OSError, TypeError, ValueError) as exc:
        logger.debug("Could not write the update page mirror: %s", type(exc).__name__)
