"""``jacked tests collect`` and ``jacked tests ids``: the test IDs on both sides of each batch of a /test-diet run.

``collect`` runs the list command of a runner on a clean tree and stores the
test IDs as a collection (``jacked.testdiet.store``). It prints the
collection ID as its last line. ``ids`` checks one batch: the before ref
and the after ref (each a collection ID or a run ID), the chain of trees
modulo the run files, and the rows of the ledger (``reconcile``). On a pass
it writes the entry of the batch into the ledger.

The legal order: commit the ledger with its planned rows, ``collect`` (the
before side of batch 1), edit the batch and set its rows to applied, commit,
``collect`` (the after side), ``ids``, and commit the ledger. The after ref
of batch N can be the before ref of batch N+1.
"""

from __future__ import annotations

import dataclasses
import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import click

from jacked.testdiet import (
    checkrecord,
    history,
    ids,
    listing,
    process,
    pytest_files,
    pytest_rootdir,
    record,
    store,
    tree,
)
from jacked.testdiet.ledger import (
    link_problem,
    load_ledger,
    parse_batches,
    print_problems,
    run_folder,
    save_ledger,
)
from jacked.testdiet.ledger_model import (
    LedgerError,
    LedgerPlace,
    Problem,
    is_hex,
    is_run_folder,
)
from jacked.testdiet.model import ListingError, emit, error_text, git_name, one_line
from jacked.testdiet.batch_history import LEDGER_NAME, committed_problems
from jacked.testdiet.idset import RefError, Sides, id_set
from jacked.testdiet.reconcile import reconcile

#: The runners whose list command names no ID for each test. Their refs are runs of the full gate.
NO_LISTING = ("jest", "go")
#: The runners whose list command gives one ID for each test, skipped tests too (``listing.ids_from_listing``).
#: The list command of nextest is its JSON listing (ruling 42), the one listing that shows #[ignore] tests.
#: A runner of ``ids.LISTING_OMITS_SKIPPED`` (vitest) has run refs only (ruling 37).
LISTED = ("pytest", "playwright", "nextest")


def collect(argv: Sequence[str], *, cwd: Path, runner: str) -> tuple[int, str | None]:
    """Run the list command ``argv`` in ``cwd`` and store its test IDs with the tree. Return (exit code, ID).

    The tree must be clean, and the list command must not change it. A list
    command that exits with a code that is not 0, a listing with an error
    line, and a listing with no ID store nothing and give exit 1. Each
    message is one line on standard error. The listing is read first, also
    when the exit code is not 0, so a listing error names the runner and the
    line number (never the text) for the real case: a runner that exits 2
    on a collection error. The collection ID is the last line on standard
    output.

    The list command has no time-out, and its output has no size cap, the
    same as the gate of ``jacked tests run``. A cap would drop the tests
    after it, and the data-integrity rule forbids a cap that drops data.

    The list command runs on the process path of the gate
    (``process.start_and_wait`` with ``process.Signals``): a SIGTERM or a
    SIGHUP goes on to it, and collect waits for it. A stop (a signal or an
    interrupt) before the write stores nothing. The exit code is then the
    code of the list command, which is 128 plus N when signal N stopped it,
    or 128 plus N (130 for an interrupt) when the command exited with 0.
    A signal during the write is noted, and the complete collection stays.
    """
    if runner in NO_LISTING:
        emit(f"collect cannot list the tests of {runner}: its list command names no ID for each test. Use a run "
             "of the full gate's selection as the ref (jacked tests run --kind full, with no parallel workers).")
        return 1, None
    if runner in ids.LISTING_OMITS_SKIPPED:
        emit(f"collect cannot list the tests of {runner}: its listing omits skipped tests, so a collection cannot "
             "show the removal of a skipped test. Use the run IDs of the two gates as the refs of ids (jacked tests "
             "run --kind full), from batch 1 on.")
        return 1, None
    if runner not in LISTED:
        emit(f"collect has no list rule for the runner {one_line(runner)}; give pytest, playwright or nextest.")
        return 1, None
    signals = process.Signals()
    signals.install()
    try:
        return _collect(list(argv), Path(cwd), runner, signals)
    except KeyboardInterrupt:
        if not signals.interrupted:  # an interrupt during the wait already has its line
            emit("collect got an interrupt, so it stores nothing.")
        return process.EXIT_INTERRUPTED, None
    finally:
        signals.restore()


def _collect(argv: list[str], cwd: Path, runner: str, signals: process.Signals) -> tuple[int, str | None]:
    """The steps of ``collect`` after the runner checks, with the stop handlers of ``signals`` set."""
    try:
        top = tree.work_tree_top(Path(cwd))
        folder = tree.work_folder(Path(cwd))
        store_path = tree.store_dir(top)
        before, problem = tree.tree_state(top)
    except tree.TreeError as exc:
        emit(f"{exc}.")
        return 1, None
    if before is None:
        emit(tree.no_tree_line(problem))
        return 1, None
    if not before.clean:
        emit("the work tree has changes that are not committed, so collect stores nothing: commit the ledger "
             "and the edits first, then run collect again.")
        return 1, None
    listed = _listing(argv, cwd, signals)
    if listed is None:
        return 1, None
    code, text = listed
    stop = _stop_code(code, signals)
    if stop is not None:
        return stop, None
    try:
        # No set: an ID that the listing gives two times names two tests (ruling 38).
        found = sorted(listing.ids_from_listing(runner, text, root=top))
    except listing.ListingFormError as exc:
        emit(f"the {runner} list command exited with {code}, so collect stores nothing." if code
             else f"{exc}, so collect stores nothing.")
        return 1, None
    except ListingError as exc:
        exited = "" if code == 0 else f" (the list command exited with {code})"
        emit(f"the {runner} listing holds an error at line {exc.line}{exited}, so collect stores nothing. Run the "
             "list command alone to see the error.")
        return 1, None
    if code != 0:
        emit(f"the {runner} list command exited with {code}, so collect stores nothing.")
        return 1, None
    if not found:
        emit(f"the {runner} listing holds no test ID, so collect stores nothing. Check the list command and "
             "its selection.")
        return 1, None
    after, problem = tree.tree_state(top)
    if after is None:
        emit(tree.no_tree_line(problem))
        return 1, None
    if after.tree != before.tree:
        emit("the list command changed the tree, so collect stores nothing. Add the files that it writes to "
             ".gitignore.")
        return 1, None
    if runner == "pytest":
        # Rulings 48 (b) and 49: the file part of each ID must resolve from one rootdir, with no ambiguity.
        try:
            problem = pytest_rootdir.listing_problem(top, before.tree, folder, pytest_rootdir.id_files(found))
        except pytest_files.ConfigReadError as exc:
            problem = f"{exc}, so collect stores nothing."
        if problem is not None:
            emit(problem)
            return 1, None
    collection = store.Collection(id=history.new_run_id(), created=record.now_utc(), runner=runner,
                                  folder=folder, command_sha=tree.command_sha(list(argv), folder=folder),
                                  tree=before, ids=tuple(found))
    stop = _stop_code(0, signals)  # a signal after the list command, before the write
    if stop is not None:
        return stop, None
    try:
        store.write_collection(store_path, collection)
    except OSError as exc:
        emit(f"collect cannot write the history store ({error_text(exc)}), so it stores nothing.")
        return 1, None
    emit(f"collected {len(found)} test ID{'' if len(found) == 1 else 's'} of {runner} in the folder "
         f"{one_line(folder)}.")
    click.echo(collection.id)
    return 0, collection.id


_LIST_COMMAND = process.Child(name="list", stdin=subprocess.DEVNULL,
                              interrupt_line="collect got an interrupt: it waits for the list command to stop, and "
                                             "then stores nothing.")


def _listing(argv: list[str], cwd: Path, signals: process.Signals) -> tuple[int, str] | None:
    """Run the list command with no shell and no input. Return its exit code and its standard output.

    It runs on the process path of the gate (``process.start_and_wait``),
    and its standard output goes to a temporary file. Its standard error
    goes to the terminal. A command that cannot start gives
    ``process.EXIT_NOT_STARTED``. The output is UTF-8; a byte that is not
    UTF-8 is kept as a lone surrogate (``model.git_name``). None, after one
    line, when the temporary file cannot be made or read.
    """
    try:
        with tempfile.TemporaryFile() as out:
            code = process.start_and_wait(argv, cwd, signals, dataclasses.replace(_LIST_COMMAND, stdout=out))
            out.seek(0)
            return code, git_name(out.read())
    except OSError as exc:
        emit(f"collect cannot keep the output of the list command in a temporary file ({error_text(exc)}), so it "
             "stores nothing.")
        return None


def _stop_code(code: int, signals: process.Signals) -> int | None:
    """The exit code of collect when a stop came (a signal or an interrupt), else None.

    It is ``code``, the code of the list command, or 128 plus the signal
    (130 for an interrupt) when that code is 0: an exit 0 says that a
    collection is stored.
    """
    if signals.received is not None:
        emit(f"collect got signal {signals.received}, so it stores nothing.")
        return code or 128 + signals.received
    if signals.interrupted:  # start_and_wait printed the line
        return code or process.EXIT_INTERRUPTED
    return None


@dataclass(frozen=True)
class IdsRequest:
    """The options of ``jacked tests ids``: the two refs, the ledger file and the number of the batch."""

    before: str
    after: str
    ledger_path: Path
    batch: int


@dataclass(frozen=True)
class _Ledger:
    """A ledger that ``ids`` checks: its value, its place, and its run folder relative to the top."""

    value: dict
    place: LedgerPlace
    folder: str


def ids_command(before: str, after: str, ledger_path: Path, batch: int) -> int:
    """The body of ``jacked tests ids``: exit 0 and write the batch entry on a pass, else exit 1.

    The work tree, the history store and the repository are those of the
    current folder. Each problem prints as one line, and nothing is written.
    On a pass, ``ids`` writes the entry of the batch (and ``id_command_sha``
    at its first pass) and prints one line.
    """
    request = IdsRequest(before=before, after=after, ledger_path=Path(ledger_path), batch=batch)
    try:
        top = tree.work_tree_top(Path(os.getcwd()))
        given = Path(os.path.abspath(request.ledger_path))
        place = LedgerPlace(store=tree.store_dir(top), ledger_dir=given.parent, top=top)
        folder = run_folder(place)
        # The place first: a file with another name is never read (quality F10).
        if folder is None or not is_run_folder(folder) or given.name != LEDGER_NAME:
            print_problems([Problem(None, "ids writes the entry of a batch, so the ledger must be the file "
                                          "ledger.json of a run folder docs/test-diet/<name> of the work tree")])
            return 1
        value = load_ledger(place.ledger_dir / given.name)
    except (LedgerError, tree.TreeError, OSError) as exc:
        print_problems([Problem(None, f"the ledger cannot be read: {error_text(exc)}")])
        return 1
    led = _Ledger(value=value, place=place, folder=folder)
    try:
        problems, sides = _check_refs(request, led)
        if sides is not None and not problems:
            problems = reconcile(sides, value, batch, place)
    except tree.TreeError as exc:
        problems, sides = [Problem(None, f"git cannot check the batch ({error_text(exc)})")], None
    if problems:
        print_problems(problems)
        return 1
    try:
        # Ruling 45: the anchor of the history of this batch, written only by an ids that passed it.
        checkrecord.record_batch(Path(place.store), (folder, value), batch,
                                 (sides.before.tree.tree, sides.after.tree.tree))
    except OSError as exc:
        print_problems([Problem(None, f"the check record of batch {batch} cannot be written: {error_text(exc)}")])
        return 1
    batches = dict(value.get("batches") or {})
    batches[str(batch)] = {"before": sides.before.tree.tree, "after": sides.after.tree.tree,
                           "before_ref": request.before, "after_ref": request.after}
    value["batches"] = batches
    if value.get("id_command_sha") is None:
        value["id_command_sha"] = sides.before.command_sha
    try:
        save_ledger(top, (*folder.split("/"), LEDGER_NAME), value)
    except (LedgerError, OSError) as exc:
        print_problems([Problem(None, f"the ledger cannot be written: {error_text(exc)}")])
        return 1
    emit(f"batch {batch} checked; commit the ledger before the next collect.")
    return 0


def _check_refs(request: IdsRequest, led: _Ledger) -> tuple[list[Problem], Sides | None]:
    """The checks before ``reconcile``: the batch number, the two refs, their command and the chain link."""
    problems: list[Problem] = []
    raw = led.value.get("batches")
    if not is_hex(led.value.get("base_tree")):
        problems.append(Problem(None, "the field base_tree is not a tree hash"))
    if raw is not None and not isinstance(raw, Mapping):
        problems.append(Problem(None, "the field batches is not an object of batch entries"))
    # The parser of ledger verify, so the two commands agree on each ledger (quality F2).
    entries, texts = parse_batches(raw if isinstance(raw, Mapping) else {})
    problems += [Problem(None, text) for text in texts]
    following = max(entries, default=0) + 1
    if request.batch != following:
        problems.append(Problem(None, f"batch {request.batch} is not the next batch: ids checks only batch "
                                      f"{following} of this ledger"))
    found = {}
    runs = tuple(store.read_runs(led.place.store))  # one read: a damaged record warns one time (quality F4)
    for flag, ref in (("--before", request.before), ("--after", request.after)):
        try:
            found[flag] = id_set(led.place.store, ref, runs)
        except RefError as exc:
            problems.append(Problem(None, f"{flag} {one_line(ref)}: {exc}"))
            continue
        side = found[flag]
        if side.states is not None and side.runner == "pytest":
            # Ruling 51: a pytest run ref gets the rootdir check of collect, with the same line.
            try:
                line = pytest_rootdir.run_problem(Path(led.place.top), side.tree.tree, side.folder, list(side.ids))
            except pytest_files.ConfigReadError as exc:
                line = f"{exc}, so ids cannot check the rootdir of this run"
            if line is not None:
                problems.append(Problem(None, f"{flag} {one_line(ref)}: {line}"))
    if len(found) < 2 or problems:
        return problems, None
    sides = Sides(before=found["--before"], after=found["--after"], runs=runs)
    if sides.before.command_sha != sides.after.command_sha:
        problems.append(Problem(None, "the two refs have different commands: both must be collections of one "
                                      "list command, or runs of one gate command, in one folder"))
    expected_command = led.value.get("id_command_sha")
    if expected_command is not None and expected_command != sides.before.command_sha:
        problems.append(Problem(None, "the command of the refs is not the id_command_sha of the ledger: each batch "
                                      "uses the command of the first batch"))
    problems += _chain_link(request.batch, led, sides)
    if not problems:
        top = Path(led.place.top)
        problems += committed_problems(led.value, top, led.folder, sides.after.tree.tree)
        # Ruling 45: each earlier batch against the check record that ids wrote when it passed that batch.
        problems += checkrecord.history_problems(led.value, entries, (Path(led.place.store), led.folder),
                                                 request.batch)
    return problems, sides


def _chain_link(batch: int, led: _Ledger, sides: Sides) -> list[Problem]:
    """The tree of --before matches base_tree (batch 1) or the after of batch N-1, modulo the run files."""
    if batch == 1:
        expected, name = led.value["base_tree"], "base_tree"
    else:
        entries, _ = parse_batches(led.value["batches"])
        expected, name = entries[batch - 1]["after"], f"the after tree of batch {batch - 1}"
    top = Path(led.place.top)
    text, read = link_problem(top, led.folder, (expected, sides.before.tree.tree), (name, "the tree of --before"))
    problems = [] if text is None else [Problem(None, text)]
    if read and tree.rev(top, f"{sides.after.tree.tree}^{{tree}}") is None:
        problems.append(Problem(None, "the tree of --after is not in the repository"))
    return problems
