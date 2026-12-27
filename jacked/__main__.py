"""The entry of the ``jacked`` program.

Every launcher ends in :func:`main`: the console script of the package
(``[project.scripts]`` in pyproject.toml), and ``python -m jacked``, which the
launchers of the native apps run.
"""

import sys

from jacked.headless import ensure_std_streams


def main():
    """Run a plain ``_hook <name>`` launch on its own, and any other command through the CLI."""
    # MUST come before importing jacked.cli: under Windows' console-less
    # pythonw.exe (what the login autostart VBS uses) sys.stdout/stderr are None,
    # and cli.py builds a rich Console at module scope. Repair the streams first
    # so nothing downstream — ours or a dependency's — trips over a None stream.
    ensure_std_streams()

    hook = None
    if sys.argv[1:2] == ["_hook"]:
        try:
            from jacked.hook_launch import launch, parse_launch

            hook = parse_launch(sys.argv[1:])
        except Exception:  # noqa: BLE001 - the CLI below runs the hook, or reports what is broken
            pass
    if hook is not None:
        # Outside the try: a hook that started has read stdin, so it never runs twice.
        launch(*hook)

    try:
        from jacked.cli import main as cli_main
    except Exception:
        # Under a supervisor or pythonw.exe this traceback goes nowhere. Keep a
        # trace in ~/.claude/jacked-boot-failure.log, then fail as before.
        try:
            from jacked.boot_failure import record_current

            record_current()
        except Exception:  # noqa: BLE001 - the original error matters more
            pass
        raise

    cli_main()


if __name__ == "__main__":
    main()
