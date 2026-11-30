"""``jacked tests affected``: the test files that a change touches, or a test command run on just those."""

from __future__ import annotations

import sys
from pathlib import Path

import click

#: The exit code of ``affected -- CMD`` when it does not choose (CMD names paths, no base, a configuration change,
#: the whole suite).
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
    Give CMD with no test paths: affected adds them. With no affected test
    file, CMD does not run and the exit code is 0. It gives exit 3 and does
    not run CMD when it cannot choose: CMD names its own test paths, no
    base, a changed test configuration (pyproject.toml, a lock file, a
    runner config) that no test names, or half the suite or more.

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
        top = _tree.work_tree_top(Path(_os.getcwd()))  # the group's command scope keeps it: select asks again for free
        language, why = _plan(command, top)
        if why:
            _model.emit(f"the command does not run: {why}")
            ctx.exit(EXIT_REFUSED)
        found = _affected.select(Path(_os.getcwd()), base, language)
    except _tree.TreeError as exc:
        _model.emit(f"{exc}.")
        raise SystemExit(1)
    except _affected.AffectedError as exc:
        _model.emit(f"no list of affected tests: {_model.one_line(str(exc))}")
        raise SystemExit(1)
    if found.note:
        _model.emit(found.note)
    _model.emit(_affected.summary(found, command=bool(command)))
    refused, warned = _affected.refusal(found), _affected.config_warning(found)
    if not command:
        for line in (refused, warned):
            if line:
                _model.emit(line)
        for path in found.tests:
            click.echo(path)
        return
    if refused:
        _model.emit(f"the command does not run: {refused}")
        ctx.exit(EXIT_REFUSED)
    if warned:
        _model.emit(warned)
    _run_on(ctx, command, found.tests, top)


def _run_on(ctx, command: tuple[str, ...], tests: tuple[str, ...], top: Path) -> None:
    """Run CMD on the test paths, or exit 3 when a path cannot reach it; nothing runs with no path."""
    from jacked.testdiet import model, process

    paths, left = _arguments(tests, process.program_argv(list(command))[0])
    if left:
        shown = ", ".join(left[:3])
        model.emit(f"the command does not run: CMD is a .cmd program, and cmd.exe would read a character in the "
                   f"name of {shown}. Run those test files by name with the runner itself.")
        ctx.exit(EXIT_REFUSED)
    if paths:
        ctx.exit(_run(list(command) + paths, top))


def _plan(command: tuple[str, ...], top: Path) -> tuple[str | None, str | None]:
    """CMD's test language (None keeps every language), and why CMD must not run, or None.

    A runner that names its own test paths would run them and the affected ones (``pytest tests`` runs the suite).
    Only a path that exists under ``top``, or a Go ``...`` pattern, counts: the value of an option the parser does
    not know (``go test -run TestX``, ``pytest -r a``) must never refuse the command.

    >>> here = Path(__file__).resolve().parent
    >>> _plan(("C:/Program Files/Python312/python.exe", "-m", "pytest", "-q"), here)
    ('py', None)
    >>> _plan(("uv", "run", "--project", "C:/My Repo", "vitest", "run"), here)
    ('js', None)
    >>> _plan(("go", "test", "-run", "TestX", "-count", "1"), here), _plan(("pytest", "-r", "a", "--color", "yes"), here)
    (('go', None), ('py', None))
    >>> _plan(("uv", "run", "pytest", "testdiet", "-n", "auto"), here.parent)[1][:38]
    'CMD names its own test paths (testdiet'
    >>> _plan(("go", "test", "./..."), here)[1][:35]
    'CMD names its own test paths (./...'
    >>> _plan((), here), _plan(("make", "test"), here)
    ((None, None), (None, None))
    """
    import subprocess

    from jacked.testdiet.runners import runner_of
    from jacked.testdiet.suite_size import named_targets
    from jacked.testdiet.testfiles import language_of

    found = runner_of(subprocess.list2cmdline(command)) if command else None
    if not found:
        return None, None
    targets = [t for t in named_targets(found[0], found[1]) if t.endswith("...") or _exists(top, t)]
    if targets:
        return None, (f"CMD names its own test paths ({', '.join(targets[:3])}), and affected would add more: give "
                      "the runner with no test paths, and affected adds the ones the change touches.")
    return language_of(found[0]), None


def _exists(top: Path, target: str) -> bool:
    try:
        return (top / target.split("::", 1)[0]).exists()
    except (OSError, ValueError):
        return False


def _arguments(tests: tuple[str, ...], program: str) -> tuple[list[str], list[str]]:
    """The test paths as arguments, and the paths left out.

    ``./`` goes before a name that starts with ``-``, so a file is never an option. A ``.cmd`` or ``.bat``
    program (``npx``) on Windows starts through cmd.exe, which reads ``&`` or ``|`` in an argument, so such a
    path is left out.

    >>> _arguments(("tests/test_a.py", "-p_test.py"), "pytest")
    (['tests/test_a.py', './-p_test.py'], [])
    >>> _arguments(("t/a&b.test.ts",), "C:/n/npx.cmd")[1] == (["t/a&b.test.ts"] if sys.platform == "win32" else [])
    True
    """
    shell_reads = sys.platform == "win32" and Path(program).suffix.lower() in (".cmd", ".bat")
    paths: list[str] = []
    left: list[str] = []
    for path in tests:
        if shell_reads and _CMD_SPECIAL.intersection(path):
            left.append(path)
        else:
            paths.append(f"./{path}" if path.startswith("-") else path)
    return paths, left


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
