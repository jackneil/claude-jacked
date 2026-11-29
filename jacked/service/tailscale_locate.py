"""The trust check of each tailscale CLI that jacked finds (the PR-2 fix pass, PR2-A).

``tailscale_cli`` gives the candidates in search order. :func:`first_trusted`
checks each one and gives the first that it can run, with every refusal
before it:

- The check is the full component walk of the candidate as found
  (``jacked.findbin.trusted_real_path``): every folder, every link and every
  hop target. The path is normalized first and never resolved.
- What runs is what was checked: :class:`Located` holds the real path that
  the walk gives.
- A launcher script (a file that starts with ``#!``) runs only in a known
  shape: the Standalone launcher of the macOS app (:func:`standalone_app`)
  or the wrapper that nixpkgs makeWrapper writes (:func:`nix_wrapper`). The
  interpreter, each folder that the script puts on a PATH and the binary
  that it runs get the walk too, on the path as written. Any other script is
  refused (:data:`SCRIPT_REFUSAL`).
- Each reason falls into one category (:func:`category`), so the card and
  the log name only what jacked read.
"""

from __future__ import annotations

import os
import posixpath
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
    "candidate is a shared sticky directory",  # anyone may add an entry (review L3)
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

# The Nix store. A test moves it to a temporary folder.
NIX_STORE = "/nix/store"
# The lines that makeShellWrapper writes for --prefix and --suffix (addValue in
# pkgs/build-support/setup-hooks/make-wrapper.sh of nixpkgs): a list variable,
# a separator and a value, each value quoted with ${v@Q}.
_ADD_START = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=\$\{\1:\+('[^'\n]*')\$\1\2\}")
_NIX_SHEBANG = re.compile(r"#! (/\S+) -e")
_NIX_EXEC = re.compile(r'exec -a "\$0" "(/[^"\n]+)" +"\$@" *')


class Located(NamedTuple):
    """The CLI that jacked runs, and each candidate that it refused before it.

    ``name`` is the path as found (``argv[0]``: the multicall tailscaled and
    snap choose the program by that name), ``program`` is the checked real
    path that runs, and ``refused`` holds ``(where, path as found, category)``.
    ``reasons`` holds the reason of the walk for each refusal, in the same
    order. A reason never holds a path, so the log can name it (review V4).
    """

    name: str | None = None
    program: str | None = None
    refused: tuple[tuple[str, str, str], ...] = ()
    reasons: tuple[str, ...] = ()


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
    # A launcher script is POSIX shell, so its path is a POSIX path on every
    # system (os.path.normpath writes backslashes on Windows).
    if match is None or posixpath.normpath(match.group(2)) != match.group(2):
        return None
    return match.group(2)


def _in_store(path: str) -> str | None:
    """``path`` when it is a normalized path in :data:`NIX_STORE`, else None."""
    return path if path.startswith(NIX_STORE.rstrip("/") + "/") and posixpath.normpath(path) == path else None


def _store_path(quoted: str) -> str | None:
    """The path in a value that ``${v@Q}`` quoted, when it is in the store (:func:`_in_store`)."""
    return _in_store(quoted[1:-1]) if len(quoted) > 1 and quoted[0] == quoted[-1] == "'" else None


def _add_value(lines: list[str], at: int) -> tuple[int, str | None]:
    """Read one --prefix or --suffix block of makeShellWrapper at ``lines[at]``: (the next line, the value)."""
    start = _ADD_START.fullmatch(lines[at])
    if start is None or at + 1 >= len(lines):
        return at, None
    var, sep = start.groups()
    prefix = re.fullmatch(rf"{var}=\$\{{{var}/{re.escape(sep)}('[^'\n]*'){re.escape(sep)}/{re.escape(sep)}\}}", lines[at + 1])
    suffix = re.fullmatch(rf"if \[\[ \${var} != \*{re.escape(sep)}('[^'\n]*'){re.escape(sep)}\* \]\]; then", lines[at + 1])
    match = prefix or suffix
    if match is None:
        return at, None
    value = match.group(1)
    body = [f"{var}={value}${var}"] if prefix else [f"    {var}=${var}{value}", "fi"]
    expected = body + [f"{var}=${{{var}#{sep}}}", f"{var}=${{{var}%{sep}}}", f"export {var}"]
    end = at + 2 + len(expected)
    return (end, value) if lines[at + 2:end] == expected else (at, None)


def nix_wrapper(script: str) -> tuple[list[str], list[str]] | None:
    """``(the files, the folders)`` that a nixpkgs makeWrapper wrapper runs and puts on a PATH, else None.

    The shape is exactly what ``makeShellWrapper`` writes for ``wrapProgram``
    with --prefix and --suffix (nixpkgs pkgs/build-support/setup-hooks/
    make-wrapper.sh, read 2026-11-28): ``#! <store shell> -e``, then the
    blocks of ``addValue``, then ``exec -a "$0" "<store binary>" "$@"``. The
    tailscale package writes such a wrapper: its postInstall runs ``ln -s
    $out/bin/tailscaled $out/bin/tailscale`` and ``wrapProgram
    $out/bin/tailscaled --prefix PATH : ...`` (pkgs/by-name/ta/tailscale/
    package.nix). Each path must be in :data:`NIX_STORE`. Any other line, and
    any path outside the store, gives None.
    """
    lines = script.split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    shebang = _NIX_SHEBANG.fullmatch(lines[0]) if lines else None
    run = _NIX_EXEC.fullmatch(lines[-1]) if len(lines) > 1 else None
    if shebang is None or run is None:
        return None
    files = [_in_store(shebang.group(1)), _in_store(run.group(1))]
    folders, at = [], 1
    while at < len(lines) - 1:
        at, value = _add_value(lines, at)
        if value is None:
            return None
        folders.append(_store_path(value))
    paths = files + folders
    return (files, folders) if all(paths) else None


def _launcher_targets(script: str) -> tuple[list[str], list[str]] | None:
    """``(the files, the folders)`` of a launcher script of a known shape, else None."""
    app = standalone_app(script)
    return ([_SHELL, app], []) if app is not None else nix_wrapper(script)


def check(path: str) -> tuple[str | None, str | None]:
    """``(the real path to run, None)``, or ``(None, the reason)`` when jacked must not run ``path``.

    Fail closed. The reason never holds a path.
    """
    from jacked.findbin import trusted_folder_refusal, trusted_real_path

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
    targets = _launcher_targets("#!" + script)
    if targets is None:
        return None, SCRIPT_REFUSAL
    files, folders = targets
    for reason in [trusted_real_path(step)[1] for step in files] + [trusted_folder_refusal(f) for f in folders]:
        if reason is not None:
            return None, reason
    return real, None


def first_trusted(candidates) -> Located:
    """The first of ``candidates`` (``(where, path)`` in search order) that :func:`check` accepts.

    A refused candidate never ends the search.
    """
    refused, reasons = [], []
    for where, path in candidates:
        real, reason = check(path)
        if reason is None:
            return Located(path, real, tuple(refused), tuple(reasons))
        refused.append((where, path, category(reason)))
        reasons.append(reason)
    return Located(refused=tuple(refused), reasons=tuple(reasons))
