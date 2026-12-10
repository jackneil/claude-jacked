"""Find a program on PATH without ever using the current folder.

Windows searches the current folder before PATH, so ``shutil.which`` would run
a ``node.cmd`` planted in a cloned repo. ``find_on_path`` walks PATH by hand:
only absolute entries, never the current folder. /show-me's render check and
/reimagine's ``hf_cli.py`` both use it.
"""

from __future__ import annotations

import os
from pathlib import Path


def find_on_path(name: str, path_env: str, *, executable: bool = False) -> Path | None:
    """The first ``name`` in an absolute PATH folder other than the current one.

    >>> find_on_path("python", os.pathsep.join([".", "relative/bin", "", "\\\\tools"])) is None
    True
    """
    here = Path.cwd().resolve()
    for entry in path_env.split(os.pathsep):
        folder = Path(entry)
        # Path.is_absolute needs a drive on Windows; os.path.isabs takes "\tools" before 3.13.
        if not entry or not folder.is_absolute():
            continue
        try:
            if folder.resolve() == here:
                continue
        except OSError:
            continue
        candidate = folder / name
        if candidate.is_file() and (not executable or os.access(candidate, os.X_OK)):
            return candidate
    return None
