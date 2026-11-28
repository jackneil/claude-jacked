"""The trust check of each tailscale CLI that jacked finds (the PR-2 fix pass, PR2-A).

``tailscale_cli`` gives the candidates in search order. :func:`first_trusted`
checks each one and gives the first that it can run, with every refusal
before it:

- The check is the full component walk of the candidate as found
  (``jacked.findbin.trusted_real_path``): every folder, every link and every
  hop target. The path is normalized first and never resolved.
- What runs is what was checked: :class:`Located` holds the real path that
  the walk gives.
- A launcher script (a file that starts with ``#!``) runs only in the
  Standalone shape of the macOS app: ``#!/bin/sh`` and one line that runs one
  absolute ``.app/Contents/MacOS/`` binary with ``"$@"``. The interpreter and
  that binary get the walk too, on the path as written. Any other script is
  refused (:data:`SCRIPT_REFUSAL`).
- Each reason falls into one category (:func:`category`), so the card and
  the log name only what jacked read.
"""

from __future__ import annotations

import os
import re
from typing import NamedTuple

from jacked.service.tailscale_paths import CHANGEABLE, MISSING, SCRIPT

SCRIPT_REFUSAL = "a launcher script that jacked cannot check"
_GONE = "a path component cannot be inspected"  # the reason of the walk for a missing file

# The reasons of ``findbin._resolve_trusted`` that say that another user can
# change a step. Every other reason says that a file is not there or that
# jacked could not read it. A test walks each reason of the walk, so a new
# reason with no category fails.
CHANGEABLE_REASONS = frozenset({
    "the root directory is writable by others",
    "a symlink sits in a shared sticky directory",
    "a symlink is not owned by the current user",
    "a path component has a mutating ACL",
    "the binary sits in a shared sticky directory",
    "a directory in a shared sticky directory is a mount point",
    *(f"{step} is {why}" for step in ("a directory", "binary")
      for why in ("not owned by the current user", "world-writable", "group-writable")),
})

# The one command line of the Standalone launcher. The installed launcher
# reads '/Applications/Tailscale.app/Contents/MacOS/tailscale "$@"' (Tailscale
# 1.104.5, read 2026-11-28), and the script of the macOS fix reads
# 'exec "/Applications/Tailscale.app/Contents/MacOS/Tailscale" "$@"'.
_NAME = r"[^\s\"'$`\\;&|<>()*?\[\]{}#!~/]"  # no shell syntax and no separator
_LAUNCH = re.compile(rf'(?:exec[ \t]+)?("?)(/(?:{_NAME}+/)*{_NAME}+\.app/Contents/MacOS/{_NAME}+)\1[ \t]+"\$@"')
_SHELL = "/bin/sh"


class Located(NamedTuple):
    """The CLI that jacked runs, and each candidate that it refused before it.

    ``name`` is the path as found (``argv[0]``: the multicall tailscaled and
    snap choose the program by that name), ``program`` is the checked real
    path that runs, and ``refused`` holds ``(where, path as found, category)``.
    """

    name: str | None = None
    program: str | None = None
    refused: tuple[tuple[str, str, str], ...] = ()


def category(reason: str) -> str:
    """The category of a refusal reason (:data:`CHANGEABLE`, :data:`MISSING` or :data:`SCRIPT`).

    >>> category("a directory is world-writable"), category(SCRIPT_REFUSAL), category(_GONE)
    ('changeable', 'script', 'missing')
    """
    if reason in CHANGEABLE_REASONS:
        return CHANGEABLE
    return SCRIPT if reason == SCRIPT_REFUSAL else MISSING


def standalone_app(script: str) -> str | None:
    """The app binary that a launcher script of the Standalone shape runs, else None.

    >>> standalone_app('#!/bin/sh\\n/Applications/Tailscale.app/Contents/MacOS/tailscale "$@"\\n')
    '/Applications/Tailscale.app/Contents/MacOS/tailscale'
    >>> standalone_app('#!/bin/sh\\nexec "/A.app/Contents/MacOS/T" "$@"\\n'), standalone_app('#!/bin/sh\\nexec /bin/ls "$@"\\n')
    ('/A.app/Contents/MacOS/T', None)
    >>> standalone_app('#!/bin/sh\\n/A.app/Contents/MacOS/T "$@"\\n/bin/rm x\\n')
    """
    lines = [line.strip() for line in script.splitlines()]
    if not lines or lines[0] != "#!" + _SHELL:
        return None
    commands = [line for line in lines[1:] if line and not line.startswith("#")]
    match = _LAUNCH.fullmatch(commands[0]) if len(commands) == 1 else None
    if match is None or os.path.normpath(match.group(2)) != match.group(2):
        return None
    return match.group(2)


def check(path: str) -> tuple[str | None, str | None]:
    """``(the real path to run, None)``, or ``(None, the reason)`` when jacked must not run ``path``.

    Fail closed. The reason never holds a path.
    """
    from jacked.findbin import trusted_real_path

    real, reason = trusted_real_path(os.path.normpath(os.path.abspath(path)))
    if reason is not None:
        return None, reason
    try:
        with open(real, "rb") as file:
            script = file.read().decode("utf-8", "replace") if file.read(2) == b"#!" else None
    except FileNotFoundError:
        return None, _GONE
    except OSError as exc:
        return None, f"jacked could not read the CLI file ({type(exc).__name__})"
    if script is None:
        return real, None
    app = standalone_app("#!" + script)
    if app is None:
        return None, SCRIPT_REFUSAL
    for step in (_SHELL, app):
        reason = trusted_real_path(step)[1]
        if reason is not None:
            return None, reason
    return real, None


def first_trusted(candidates) -> Located:
    """The first of ``candidates`` (``(where, path)`` in search order) that :func:`check` accepts.

    A refused candidate never ends the search.
    """
    refused = []
    for where, path in candidates:
        real, reason = check(path)
        if reason is None:
            return Located(path, real, tuple(refused))
        refused.append((where, path, category(reason)))
    return Located(refused=tuple(refused))
