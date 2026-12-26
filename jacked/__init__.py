"""
Claude Jacked - Multi-account manager + skills suite for Claude Code (and Codex).

Installs a curated suite of skills, commands, agents, and behavioral rules
into Claude Code, and runs a web dashboard + tray service for managing
multiple Claude/Codex accounts with live usage tracking and auto-swap.

  uv tool install claude-jacked && jacked install
"""

import os as _os
import sys as _sys

__version__ = "0.124.2"

__all__ = [
    "__version__",
]


def _keep_bundle_sealed(prefix: str, platform: str = _sys.platform) -> bool:
    """Stop bytecode writes when ``prefix`` is the runtime of the macOS app.

    The macOS app is sealed by its signature: one ``__pycache__`` file written
    into it and the seal no longer verifies. The bundle's Python runs with
    ``-I``, which ignores ``PYTHONDONTWRITEBYTECODE``, so every process that
    imports jacked from the app sets the flag itself. True when it did.

    macOS only. The Windows and Linux bundles are not sealed, and their
    updaters do not keep file times, so the shipped bytecode is stale after an
    update: there the first run must be free to write a fresh cache, or every
    start compiles the whole package again.

    >>> _keep_bundle_sealed("/no/such/runtime", "darwin")
    False
    >>> _keep_bundle_sealed("/no/such/runtime", "win32")
    False
    """
    if platform != "darwin":
        return False
    if not _os.path.isfile(_os.path.join(prefix, _os.pardir, "jacked-bundle.json")):
        return False
    _sys.dont_write_bytecode = True
    return True


_keep_bundle_sealed(_sys.prefix)
