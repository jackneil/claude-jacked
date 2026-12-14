"""The bodies of ``jacked tests ledger verify PATH`` and ``jacked tests ledger baseline PATH``.

``verify_ledger`` checks the ledger of HEAD, not the file of the work tree:
the HEAD link skips the run files, so a committed ledger that differs from
the file would pass with no check of its own. The file must be the
``ledger.json`` of HEAD, or one line says so. A ledger outside the work
tree (the report mode, in the common git directory) is in no commit: its
file is the ledger, and ``verify_ledger`` refuses each applied row of it.

``ledger digest`` prints the ``row_digest`` of each row of the file.

``ledger baseline`` writes the baseline evidence of a ledger of a run folder
(``baseline.write_evidence``), the file that ``ledger verify`` reads for the
baseline. ``jacked tests ids`` writes it too, at each batch where the store
and the evidence of HEAD differ; a ledger with no batch (each cut is
proposed) gets it from this command.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from jacked.testdiet import baseline, ledger_proofs, ledger_rows, privacy, tree, treefiles
from jacked.testdiet.ledger import (
    load_ledger,
    parse_ledger,
    print_problems,
    read_ledger_bytes,
    run_folder,
    save_ledger,
    verify_ledger,
)
from jacked.testdiet.ledger_model import LedgerError, LedgerPlace, LinkError, Problem, is_run_folder, row_digest
from jacked.testdiet.model import emit, error_text, one_line
from jacked.testdiet.public_words import with_public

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


def open_run_ledger(path: Path, use: str) -> tuple[dict, LedgerPlace, str] | None:
    """The ledger of the work tree at ``path``, its place and its run folder, or None after one line.

    The ledger must be the file ``ledger.json`` of a run folder of the work
    tree. The place is checked first, so a file with another name is never
    read. ``use`` starts the line of a ledger in another place ("ids writes
    the entry of a batch").
    """
    try:
        top = tree.work_tree_top(Path(os.getcwd()))
        given = Path(os.path.abspath(path))
        place = LedgerPlace(store=tree.store_dir(top), ledger_dir=given.parent, top=top)
        folder = run_folder(place)
        if folder is None or not is_run_folder(folder) or given.name != "ledger.json":
            print_problems([Problem(None, f"{use}, so the ledger must be the file ledger.json of a run folder "
                                          "docs/test-diet/<name> of the work tree")])
            return None
        return load_ledger(place.ledger_dir / given.name), place, folder
    except (LedgerError, tree.TreeError, OSError) as exc:
        print_problems([Problem(None, f"the ledger cannot be read: {error_text(exc)}")])
        return None


def baseline_command(path: Path) -> int:
    """Write the baseline evidence of the ledger at ``path`` and its ``baseline_sha``: exit 0, else exit 1.

    The baseline run must be in the history store of this clone and prove the
    base tree. The ledger and each proof patch must hold no private value of
    this machine. Each problem prints one line. When a check fails, nothing
    is written. When the ledger cannot be written after the evidence, the new
    evidence stays in the run folder with no ``baseline_sha`` that names it,
    so ``ledger verify`` refuses it until the command passes.
    """
    opened = open_run_ledger(path, "ledger baseline writes the baseline evidence of a run folder")
    if opened is None:
        return 1
    value, place, folder = opened
    # It writes the evidence and the ledger, so first the full privacy check of the ledger and each proof patch.
    machine = with_public(privacy.machine_values(), place.top, value.get("base_tree"))
    private = (ledger_rows.privacy_problems(value, machine)
               + ledger_proofs.patch_privacy_problems(Path(place.ledger_dir), machine))
    if private:
        print_problems(private)
        return 1
    _, line = baseline.write_evidence(baseline.EvidencePlace(Path(place.store), Path(place.top), folder), value)
    if line is None:
        try:
            save_ledger(Path(place.top), (*folder.split("/"), "ledger.json"), value)
        except (LedgerError, OSError) as exc:
            line = f"the ledger cannot be written ({error_text(exc)})"
    if line is not None:
        print_problems([Problem(None, line)])
        return 1
    emit(f"the baseline evidence is written to {one_line(folder)}/baseline.json: commit it with the ledger, then "
         "run ledger verify.")
    return 0


def digest_command(path: Path) -> int:
    """``jacked tests ledger digest PATH``: print the ``row_digest`` of each row of the ledger file at ``path``.

    It reads the file of the work tree, not HEAD, runs no git and writes
    nothing. A proof holds the digest of the row as it was when the proof
    ran, so the model writes the digest with the result of a proof, never
    later: a digest that a command wrote into a stale proof would make it
    pass. Each line is the key of the row (or ``row N``) and its digest.
    """
    try:
        value = load_ledger(path)
    except (LedgerError, OSError) as exc:
        print_problems([Problem(None, f"the ledger cannot be read ({error_text(exc)})")])
        return 1
    rows = value.get("rows")
    if not isinstance(rows, list):
        print_problems([Problem(None, "the ledger has no list of rows")])
        return 1
    for index, row in enumerate(rows):
        if isinstance(row, Mapping):
            key = row.get("key") if isinstance(row.get("key"), str) else f"row {index + 1}"
            print(f"{one_line(key)} {row_digest(row)}")
    return 0
