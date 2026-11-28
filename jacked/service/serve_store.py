"""The raw TCP forward to the service port that a check found, on disk.

``jacked.service.serve_forward`` stores a seen forward here, so a restart
with a CLI that still fails does not fail open.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)


def _default_store_path() -> Path:
    from jacked.memory.vault import jacked_home

    return jacked_home() / ".claude" / "jacked-serve-forward.json"


class SeenStore:
    """The raw TCP forward to the service port that a check found, on disk.

    A restart reads it, so a restart with a CLI that still fails does not
    fail open. The file holds the port and its fix only (no host names).
    """

    def __init__(self, path: Callable[[], Path] = _default_store_path) -> None:
        self._path = path

    def load(self, port: int) -> dict | None:
        try:
            data = json.loads(self._path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            logger.warning("Could not read the stored tailscale serve state (%s).", type(exc).__name__)
            return None
        entry = data.get("ports", {}).get(str(port)) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            return None
        off = entry.get("off")
        return {
            "off": tuple(str(command) for command in off) if isinstance(off, list) else (),
            "foreground": bool(entry.get("foreground")),
            "by_name": bool(entry.get("by_name")),
        }

    def save(self, port: int, fix: dict | None) -> None:
        """Store the forward to ``port``, or remove the file when ``fix`` is None."""
        from jacked.atomic_io import atomic_write_text

        path = self._path()
        try:
            if fix is None:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            entry = {"off": list(fix["off"]), "foreground": bool(fix["foreground"]), "by_name": bool(fix["by_name"])}
            atomic_write_text(path, json.dumps({"version": 1, "ports": {str(port): entry}}, indent=2) + "\n")
        except OSError as exc:
            logger.warning("Could not store the tailscale serve state (%s).", type(exc).__name__)
