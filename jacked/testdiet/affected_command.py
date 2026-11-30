"""``jacked tests affected``: the test files that a change touches, or a test command run on just those."""

from __future__ import annotations

import sys
from pathlib import Path

import click

#: The exit code of ``affected -- CMD`` when it does not choose (no base, a configuration change, the whole suite).
EXIT_REFUSED = 3
#: Characters that cmd.exe reads in the arguments of a .cmd program (npx.cmd): a test path never needs them.
_CMD_SPECIAL = frozenset('&|<>^%!"')


@click.command(name="affected", context_settings={"ignore_unknown_options": True,
                                                  "allow_interspersed_args": False})
@click.option("--base", default=None, metavar="REF",
              help="Count the changes since the merge base of HEAD and REF. Default REF: origin/HEAD, else "
                   "origin/main, else origin/master; with none of them, only the changes since HEAD count.")
@click.argument("command", nargs=-1, type=click.UNPROCESSED)
@click.pass_context
def affected_command(ctx, base, command):
    """List the test files that the change touches, one path per line, or run CMD on them.

    Usage: jacked tests affected [--base REF] [-- CMD...]. The change is the
    work tree against the base: commits, changes that are not committed
    (deletions too) and untracked files that git does not ignore. Paths are
    relative to the top of the work tree. A line on stderr gives the counts.

    With CMD, it runs CMD in the top folder of the work tree with the paths
    of CMD's language as extra arguments, and gives the exit code of CMD.
    With no affected test file, CMD does not run and the exit code is 0. It
    gives exit 3 and does not run CMD when it cannot choose: no base, a
    changed test configuration (pyproject.toml, a lock file, a runner
    config), or half the suite or more.

    \b
    A test file is affected when it is a changed file, or when its text
    names a changed file:
      Python: the whole dotted module name (an import, or a string such as
        "pkg.mod.attr"), or from pkg import mod. src/ is cut from the name.
        A changed conftest.py affects every test file under its folder.
      JavaScript, TypeScript: a quoted specifier that ends in /<stem> or
        /<stem>.<ext>; index.* is its folder.
      Go: a changed .go file in the same folder.
      Any file: its path, or a suffix of its path of two segments or more.
    One level only: a test of a module that imports a changed module is not
    listed.
    """
    import os as _os

    from jacked.testdiet import affected as _affected
    from jacked.testdiet import model as _model
    from jacked.testdiet import tree as _tree

    try:
        found = _affected.select(Path(_os.getcwd()), base, _language(command))
        top = _tree.work_tree_top(Path(_os.getcwd()))  # the group's command scope kept it: no second git call
    except _tree.TreeError as exc:
        _model.emit(f"{exc}.")
        raise SystemExit(1)
    except _affected.AffectedError as exc:
        _model.emit(f"no list of affected tests: {_model.one_line(str(exc))}")
        raise SystemExit(1)
    if found.note:
        _model.emit(found.note)
    _model.emit(_affected.summary(found, command=bool(command)))
    refused = _affected.refusal(found)
    if not command:
        if refused:
            _model.emit(refused)
        for path in found.tests:
            click.echo(path)
        return
    if refused:
        _model.emit(f"the command does not run: {refused}")
        ctx.exit(EXIT_REFUSED)
    paths = _arguments(found.tests)
    if paths:
        ctx.exit(_run(list(command) + paths, top))


def _language(command: tuple[str, ...]) -> str | None:
    """The test language of CMD's runner (pytest takes .py files), or None to keep every language."""
    from jacked.testdiet.runners import runner_of
    from jacked.testdiet.testfiles import language_of

    found = runner_of(" ".join(command)) if command else None
    return language_of(found[0]) if found else None


def _arguments(tests: tuple[str, ...]) -> list[str]:
    """The test paths as arguments: ``./`` before a name that starts with ``-``, so a file is never an option.

    On Windows a path that cmd.exe would read (``&``, ``|``) is left out with a line, because CMD can be a
    ``.cmd`` program (``npx``) that cmd.exe starts.

    >>> _arguments(("tests/test_a.py", "-p_test.py"))
    ['tests/test_a.py', './-p_test.py']
    """
    from jacked.testdiet.model import emit

    paths = []
    for path in tests:
        if sys.platform == "win32" and _CMD_SPECIAL.intersection(path):
            emit(f"the test file {path!r} is left out: cmd.exe would read a character of its name")
            continue
        paths.append(f"./{path}" if path.startswith("-") else path)
    return paths


def _run(argv: list[str], top: Path) -> int:
    """Run ``argv`` in ``top`` in a machine turn, as ``jacked tests run`` runs a gate; its exit code comes back."""
    from jacked.testdiet import process
    from jacked.testdiet.model import emit
    from jacked.testdiet.turn import machine_turn

    signals = process.Signals()
    signals.install()
    try:
        with machine_turn(None, 0, top.name) as env:
            child = process.Child(name="test", env=env,
                                  interrupt_line="affected got an interrupt: it waits for the test command to stop.")
            return process.start_and_wait(argv, top, signals, child)
    except KeyboardInterrupt:
        if signals.code is not None:
            return signals.code
        emit("affected got an interrupt before the test command started, so the command did not run.")
        return process.EXIT_INTERRUPTED
    finally:
        signals.restore()
