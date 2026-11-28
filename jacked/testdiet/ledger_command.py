"""The body of ``jacked tests ledger verify PATH``: the committed ledger, checked.

``verify_ledger`` checks the ledger of HEAD, not the file of the work tree:
the HEAD link skips the run files, so a committed ledger that differs from
the file would pass with no check of its own. The file must be the
``ledger.json`` of HEAD, or one line says so. A ledger outside the work
tree (the report mode, in the common git directory) is in no commit: its
file is the ledger, and ``verify_ledger`` refuses each applied row of it.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from jacked.testdiet import tree, treefiles
from jacked.testdiet.ledger import parse_ledger, print_problems, read_ledger_bytes, run_folder, verify_ledger
from jacked.testdiet.ledger_model import LedgerError, LedgerPlace, LinkError, Problem
from jacked.testdiet.model import emit, error_text, one_line

#: What the line of a ledger that is not the committed one tells the user to do.
_COMMIT = "ledger verify reads the committed ledger, so commit the ledger, then run ledger verify"


def verify_command(path: Path) -> int:
    """Exit 0 when the ledger of HEAD at ``path`` is ready, else exit 1 with one line for each problem.

    The work tree, the history store and the repository are those of the
    current folder. A ledger that cannot be read prints one line, and so does
    a file that is not the ledger of HEAD. A ledger outside the work tree (the
    report mode) is not a gate: its line says so, and it is never "ready".
    """
    try:
        top = tree.work_tree_top(Path(os.getcwd()))
        given = Path(os.path.abspath(path))
        place = LedgerPlace(store=tree.store_dir(top), ledger_dir=given.parent, top=top)
        try:
            folder = run_folder(place)  # R5-9: one read of the run folder, for each step below
        except LinkError as exc:  # the line of verify_ledger for a linked folder, one time
            print_problems([Problem(None, f"the ledger cannot be checked: {exc}")])
            return 1
        ledger, line = committed_ledger(place, given.name, folder)  # a linked ledger.json: "cannot be read"
    except (LedgerError, tree.TreeError, OSError) as exc:
        # git's error line can hold the home path: the line goes through the redaction of print_problems.
        print_problems([Problem(None, f"the ledger cannot be read: {error_text(exc)}")])
        return 1
    if ledger is None:
        print_problems([Problem(None, line)])
        return 1
    problems = verify_ledger(ledger, place, folder=folder)
    if problems:
        print_problems(problems)
        return 1
    count = len(ledger.get("rows") or [])
    rows = f"{count} row{'' if count == 1 else 's'}"
    if folder is None:
        # The report mode: the ledger is in no commit and has no HEAD tie, so its result is no verdict for a PR.
        emit(f"the ledger is a report outside the work tree, not a gate: it gives no ready verdict for a pull "
             f"request. Its {rows} pass the checks of a report.")
        return 0
    emit(f"the ledger is ready: {rows}.")
    return 0


def committed_ledger(place: LedgerPlace, name: str, folder: str | None) -> tuple[Mapping | None, str]:
    """The ledger to check, from the blob of HEAD, or None and the line that says why.

    The file ``name`` of the ledger folder is read in that folder, never at a
    path that the OS resolves another way. Its value must be the value of the
    blob of HEAD at the same path: the values compare, not the bytes, so a
    checkout with other line ends (``core.autocrlf``) is the same ledger.
    ``folder`` is the run folder of the ledger (``run_folder``), or None.
    """
    data = read_ledger_bytes(Path(place.ledger_dir) / name)
    if folder is None:
        return parse_ledger(data), ""
    rel = name if folder == "." else f"{folder}/{name}"
    blob = treefiles.blob_at(Path(place.top), "HEAD", rel)
    if blob is None:
        return None, f"HEAD holds no {one_line(rel)}: {_COMMIT}"
    committed = parse_ledger(blob)
    if parse_ledger(data) != committed:
        return None, f"the ledger {one_line(rel)} in the work tree is not the {one_line(name)} of HEAD: {_COMMIT}"
    return committed, ""
