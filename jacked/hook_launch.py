"""What ``jacked _hook <name>`` needs, and nothing else.

An agent starts one process for each hook of each event: three in a normal
turn, and a new session waits for its SessionStart hook. The import of
``jacked.cli`` was most of the CPU of such a process (#466), so
``jacked/__main__.py`` asks :func:`parse_launch` first and runs a plain hook
launch from here.

The click command ``_hook`` calls the same :func:`run_hook`, so the two paths
accept the same names and run the same script. The process setup that a hook
depends on (:func:`degrade_unencodable_output`, :func:`setup_logging`) is here
too, and ``jacked.cli`` uses it for every command.

Keep the imports of this module to the standard library, and to what is cheap
to load. A name that ``jacked.cli`` needs from here must not move to an older
module: a process that is mid-upgrade can hold the old copy of that one (see
``jacked.mixed_generation``).
"""

from __future__ import annotations

import errno
import importlib
import os
import sys


def degrade_unencodable_output() -> None:
    """Make Windows stdout and stderr replace a character that they cannot encode.

    Windows legacy consoles (cp1252 / cp437 OEM) can't encode glyphs like → or −;
    without this, ANY jacked subcommand that prints one dies with
    UnicodeEncodeError. That crash silently aborted the tray-update batch (a
    `jacked _update_status`/`jacked install --force` step exits non-zero, the
    batch's DRIFT_GUARD bails, and the service is never restarted) and made
    `jacked install` look failed. Degrade unencodable chars to a placeholder
    instead of raising — ASCII output is unaffected. Belt-and-suspenders with the
    ASCII-only install summary; this also covers any stray glyph elsewhere.
    """
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def setup_logging(verbose: bool = False) -> None:
    """Configure logging based on verbosity."""
    import logging

    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )


def valid_hook_names() -> frozenset[str]:
    """Allowlist of hook names derived from files in data/hooks/.

    Using the filesystem as the single source of truth means adding a
    new hook doesn't require updating a separate list.
    """
    hooks_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "hooks")
    try:
        files = os.listdir(hooks_dir)
    except OSError:
        return frozenset()
    return frozenset(
        name.removesuffix(".py") for name in files if name.endswith(".py") and not name.startswith("_")
    )


def parse_launch(argv: list[str]) -> tuple[str, list[str]] | None:
    """The hook name and the extra arguments of a plain ``_hook <name> ...``, or None.

    None leaves the command to click, which owns every other case: a name off
    the list, ``--help``, and the arguments that click changes before the hook
    gets them (``--``, and on Windows ``~``, ``%VAR%`` and wildcards). No
    command that jacked installs holds one of those.

    >>> parse_launch(["_hook", "qa_suggest", "--runtime", "codex"])
    ('qa_suggest', ['--runtime', 'codex'])
    >>> parse_launch(["_hook", "session_start"])
    ('session_start', [])
    >>> [parse_launch(argv) for argv in (
    ...     [], ["_hook"], ["install"], ["-v", "_hook", "qa_suggest"], ["_hook", "../etc"], ["_hook", "--help"],
    ...     ["_hook", "qa_suggest", "--help"], ["_hook", "qa_suggest", "--", "x"], ["_hook", "qa_suggest", "%TEMP%"],
    ... )] == [None] * 9
    True
    """
    if len(argv) < 2 or argv[0] != "_hook" or argv[1] not in valid_hook_names():
        return None
    extra = argv[2:]
    if any(arg.startswith("--help") or not arg.replace("-", "").replace("_", "").isalnum() for arg in extra):
        return None
    return argv[1], extra


def run_hook(name: str, hook_args: list[str] | tuple[str, ...]) -> None:
    """Run the hook script *name*, or refuse a name that is not on the list."""
    if name not in valid_hook_names():
        # Retired/unknown hooks FAIL OPEN (exit 0): a stale settings.json entry
        # (e.g. the removed security_gatekeeper wired as PreToolUse) must never
        # block the user's tool calls between a package upgrade and the
        # `jacked install` that prunes the entry. Exit 2 would mean "deny".
        print(f"Unknown hook: {name} (retired? run `jacked install` to prune)", file=sys.stderr)
        sys.exit(0)

    # A broken install exits 1, never 2: an agent reads 2 as a decision ("deny",
    # or on a Codex Stop hook "go on", with this error text as the prompt).
    try:
        module = importlib.import_module(f"jacked.data.hooks.{name}")
    except ImportError as e:
        print(f"Hook import failed: {name} ({e})", file=sys.stderr)
        sys.exit(1)

    if not hasattr(module, "main"):
        print(f"Hook has no main(): {name}", file=sys.stderr)
        sys.exit(1)

    # Forward extra argv only when present, so no-parameter hook mains keep
    # working (they're always invoked without extra args).
    if hook_args:
        module.main(list(hook_args))
    else:
        module.main()


def launch(name: str, hook_args: list[str]) -> None:
    """Run one hook as this whole process, then exit with the code that click gives. Never returns.

    The return value of a hook is not an exit code. Ctrl-C and an agent that
    closed the pipe end the process with exit 1 and no traceback.
    """
    degrade_unencodable_output()
    setup_logging()
    try:
        run_hook(name, hook_args)
    except (EOFError, KeyboardInterrupt):
        print("\nAborted!", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        if exc.errno != errno.EPIPE:
            raise
        # The interpreter flushes both streams as it exits. On the closed pipe
        # that fails again and turns the exit code into 120.
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
        sys.exit(1)
    sys.exit(0)
