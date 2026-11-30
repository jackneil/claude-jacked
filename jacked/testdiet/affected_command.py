"""``jacked tests affected``: the test files that a change touches, or a test command run on just those."""

from __future__ import annotations

from pathlib import Path

import click

from jacked.testdiet.model import DEFAULT_BRANCH_REF


@click.command(name="affected", context_settings={"ignore_unknown_options": True,
                                                  "allow_interspersed_args": False})
@click.option("--base", default=None, metavar="REF",
              help=f"Count the changes since the merge base of HEAD and REF. Default REF: {DEFAULT_BRANCH_REF}; "
                   "when it does not exist, only the changes since HEAD count.")
@click.argument("command", nargs=-1, type=click.UNPROCESSED)
@click.pass_context
def affected_command(ctx, base, command):
    """List the test files that the change touches, one path per line, or run CMD on them.

    Usage: jacked tests affected [--base REF] [-- CMD...]. The change is the
    work tree against the base: commits, changes that are not committed
    (deletions too) and untracked files that git does not ignore. Paths are
    relative to the top of the work tree. A line on stderr gives the counts.

    With CMD, it runs CMD in the top folder of the work tree with the paths
    as extra arguments, and gives the exit code of CMD. With no affected
    test file, CMD does not run and the exit code is 0.

    \b
    A test file is affected when it is a changed file, or when its text
    names a changed file:
      Python: the whole dotted module name (an import, or a string such as
        "pkg.mod.attr"), or from pkg import mod. src/ is cut from the name.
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
        found = _affected.select(Path(_os.getcwd()), base)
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
    if not command:
        for path in found.tests:
            click.echo(path)
        return
    if found.tests:
        ctx.exit(_run(list(command) + list(found.tests), top))


def _run(argv: list[str], top: Path) -> int:
    """Run ``argv`` in ``top`` as ``jacked tests run`` runs a gate: stop signals go on to it, its exit code comes back."""
    from jacked.testdiet import process
    from jacked.testdiet.model import emit

    child = process.Child(name="test", interrupt_line="affected got an interrupt: it waits for the test command to stop.")
    signals = process.Signals()
    signals.install()
    try:
        return process.start_and_wait(argv, top, signals, child)
    except KeyboardInterrupt:
        if signals.code is not None:
            return signals.code
        emit("affected got an interrupt before the test command started, so the command did not run.")
        return process.EXIT_INTERRUPTED
    finally:
        signals.restore()
