"""The ID check of one batch: the tests that the batch removed, renamed or added must match the rows of the ledger.

``jacked tests ids`` (``jacked.testdiet.collect.ids_command``) calls
``reconcile`` with the two sides of a batch (``jacked.testdiet.idset``).
The rules:

- Only a row with the status applied and a batch up to N counts. A proposed
  row counts as no row, so its test must still be on the after side. A
  planned row of a later batch is not a problem.
- Each test that the batch removed needs a counted delete or consolidate
  row, or a counted row that renames it.
- Each test that the batch added is a new ID of a row of batch N, or the
  test of a retain row of batch N that restores it (``restore_reason``).
  Each new ID of a row of batch N is on the after side. The rows of earlier
  batches are history: a later batch can cut a test that they renamed.
- A counted delete row whose test is on the after side, and a keeper that is
  not on the after side (or did not pass, when the after side is a run),
  are problems.
- A side from a collection of a runner whose listing omits skipped tests
  (``ids.LISTING_OMITS_SKIPPED``) cannot show a test that is skipped in the
  baseline. A row of such a test is a problem that says to use run refs.
- A counted dead-target row gets the checks of ``ledger verify`` for its
  form, with the before tree of batch N as the tree of its batch.
- A file that the batch deleted outside the run files must hold a test of
  the before side or of the baseline: a run never deletes production code.
  The one exception is an ``__init__.py`` or a ``conftest.py`` of a folder
  that the batch emptied of its tests and removed (ruling 34).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from jacked.testdiet import baseline, deadtarget, ids, ledger_rows, store, tree
from jacked.testdiet.idset import IdSet, Sides, deleted_paths, side_files
from jacked.testdiet.ledger import run_folder
from jacked.testdiet.ledger_model import (
    BATCH_KEY_RE,
    CUTS,
    Check,
    LedgerPlace,
    Problem,
    has_text,
    is_hex,
    is_run_file,
    resolve_files,
)
from jacked.testdiet.model import error_text, one_line

logger = logging.getLogger(__name__)

#: The files that a batch can delete with a folder that it emptied of its tests (ruling 34).
EMPTIED_FOLDER_FILES = ("__init__.py", "conftest.py")


def reconcile(sides: Sides, ledger: Mapping, batch: int, place: LedgerPlace) -> list[Problem]:
    """Return each problem of batch ``batch`` with the two sides ``sides``. An empty list means a pass.

    It never raises: a check that cannot run is a problem too.
    """
    check = Check(ledger=ledger, place=place)
    found: list[Problem] = []
    base = _Baseline(place, ledger)
    try:
        ledger_rows.check_static(check, Path(place.top))
        found += _unread_rows(ledger, check.rows)
        dead = _dead_target_problems(sides, check, batch, base)
        found += id_problems(sides, check.rows, batch, _blind_ids(sides, check.rows, batch, base))
        found += dead + _deleted_problems(sides, check, batch, base)
    except Exception as exc:  # noqa: BLE001 -- a check that cannot run fails the batch, never a traceback
        logger.debug("reconcile: a check stopped", exc_info=True)
        found.append(Problem(None, f"a check of the batch stopped ({error_text(exc)}), so batch {batch} "
                                   "is not checked"))
    return base.problems + found


class _Baseline:
    """The baseline of the ledger: read at most one time, with at most one problem line when it is missing."""

    def __init__(self, place: LedgerPlace, ledger: Mapping) -> None:
        self.place, self.ledger = place, ledger
        self.read = False
        self.value: baseline.Baseline | None = None
        self.problems: list[Problem] = []

    def get(self) -> baseline.Baseline | None:
        if not self.read:
            self.read = True
            self.value, reason = baseline.load_baseline(self.place.store, self.ledger,
                                                        store.read_runs(self.place.store))
            if self.value is None:
                self.problems.append(Problem(None, f"{reason}, so ids cannot read the baseline that this batch "
                                                   "needs"))
        return self.value

    def take(self, value: baseline.Baseline | None) -> None:
        """Keep a baseline that ``baseline.check_baseline`` read; its own line says why when it is None."""
        self.read, self.value = True, value


def counted_rows(rows: Sequence[tuple[str, Mapping]], batch: int) -> list[tuple[str, Mapping]]:
    """The rows that count for batch ``batch``: the status applied, and a batch from 1 to ``batch``."""
    return [(label, row) for label, row in rows
            if row["status"] == "applied" and isinstance(row.get("batch"), int) and row["batch"] <= batch]


def id_problems(sides: Sides, rows: Sequence[tuple[str, Mapping]], batch: int,
                blind: frozenset[str] = frozenset()) -> list[Problem]:
    """The rules of the test IDs, on the valid rows ``rows`` (``Check.rows``). No git, no store.

    ``blind`` holds the tests that a side cannot show (a skipped test in a
    collection of a runner whose listing omits it). The row of such a test
    gets one problem that says so, and no line that says the test is not on
    the after side.
    """
    before, after = sides.before.ids, sides.after.ids
    counted = counted_rows(rows, batch)
    current = [(label, row) for label, row in counted if row["batch"] == batch]
    problems: list[Problem] = []
    cut = {row["id"] for _, row in counted if row["mark"] in CUTS}
    renamed = {row["id"] for _, row in counted if row.get("renamed_to")}
    for test_id in sorted(before - after):
        if test_id not in cut and test_id not in renamed:
            problems.append(Problem(None, f"the test {one_line(test_id)} is gone after batch {batch}, and no "
                                          f"applied delete, consolidate or rename row of batch {batch} or "
                                          "before names it"))
    targets = {new for _, row in current for new in row.get("renamed_to") or []}
    restored = {row["id"] for _, row in current if _restores(row)}
    for test_id in sorted(after - before):
        if test_id not in targets and test_id not in restored:
            problems.append(Problem(None, f"the test {one_line(test_id)} is new after batch {batch}, and no "
                                          f"applied row of batch {batch} names it in renamed_to or restores it"))
    runner = next((s.runner for s in (sides.before, sides.after) if s.states is None), "")
    for label, row in [*counted, *((label, row) for label, row in rows if row["status"] == "proposed")]:
        if row["id"] in blind:
            problems.append(Problem(label, f"the test {one_line(row['id'])} is skipped in the baseline, and the "
                                           f"{runner} listing omits skipped tests, so the ID check cannot see it: "
                                           "use the run IDs of the two gates as the refs (the JUnit report lists "
                                           "skipped tests)"))
    for label, row in current:
        if row["id"] in blind:
            continue
        for new in row.get("renamed_to") or []:
            if new not in after:
                problems.append(Problem(label, f"the new ID {one_line(new)} of renamed_to is not in the tests "
                                               f"after batch {batch}"))
        if _restores(row) and row["id"] not in after:
            problems.append(Problem(label, f"the row restores the test {one_line(row['id'])}, and it is not in "
                                           f"the tests after batch {batch}"))
    for label, row in counted:
        if row["mark"] == "delete" and row["id"] in after:
            problems.append(Problem(label, f"the row deletes the test {one_line(row['id'])}, and the test is "
                                           f"still in the tests after batch {batch}"))
        problems += _keeper_problems(label, row, sides.after, batch)
    for label, row in rows:
        if row["status"] == "proposed" and row["id"] not in after and row["id"] not in blind:
            problems.append(Problem(label, f"the row is proposed, so its test {one_line(row['id'])} must stay, "
                                           f"and it is not in the tests after batch {batch}"))
    return problems


def _restores(row: Mapping) -> bool:
    """True for a restore row (rulings 4 and 33): a retain row with the reason of the restore."""
    return row["mark"] == "retain" and has_text(row.get("restore_reason"))


def _keeper_problems(label: str, row: Mapping, after: IdSet, batch: int) -> list[Problem]:
    keeper = row.get("keeper")
    if not has_text(keeper):
        return []
    if keeper not in after.ids:
        return [Problem(label, f"the keeper {one_line(keeper)} is not in the tests after batch {batch}")]
    state = None if after.states is None else after.states.get(keeper)
    if after.states is not None and state != "passed":
        return [Problem(label, f"the keeper {one_line(keeper)} is {one_line(state) or 'not recorded'} in the "
                               "after run; a keeper must pass")]
    return []


def _blind_ids(sides: Sides, rows: Sequence[tuple[str, Mapping]], batch: int, base: _Baseline) -> frozenset[str]:
    """The tests of the counted and proposed rows that a collection side cannot show (ruling 35)."""
    if not any(s.states is None and s.runner in ids.LISTING_OMITS_SKIPPED for s in (sides.before, sides.after)):
        return frozenset()
    read = [row["id"] for _, row in counted_rows(rows, batch)]
    read += [row["id"] for _, row in rows if row["status"] == "proposed"]
    value = base.get() if read else None
    if value is None:
        return frozenset()
    return frozenset(test_id for test_id in read if baseline.state_of(value.states.get(test_id)) == "skipped")


def _unread_rows(ledger: Mapping, valid: Sequence[tuple[str, Mapping]]) -> list[Problem]:
    """One problem for each row that ``ledger_rows.check_static`` did not accept: no rule can count it."""
    rows = ledger.get("rows")
    if not isinstance(rows, list):
        return [Problem(None, "the field rows is not a list of rows")]
    accepted = {id(row) for _, row in valid}
    problems = []
    for index, row in enumerate(rows):
        if id(row) in accepted:
            continue
        key = row.get("key") if isinstance(row, Mapping) else None
        label = key if isinstance(key, str) else f"row {index + 1}"
        problems.append(Problem(label, "the row cannot be read, so the ID check cannot count it; "
                                       "jacked tests ledger verify names the cause"))
    return problems


def batch_entries(ledger: Mapping) -> dict[int, Mapping]:
    """The valid entries of the field batches, by batch number. Each other entry is left out."""
    raw = ledger.get("batches")
    if not isinstance(raw, Mapping):
        return {}
    return {int(key): entry for key, entry in raw.items()
            if isinstance(key, str) and BATCH_KEY_RE.fullmatch(key) and isinstance(entry, Mapping)
            and is_hex(entry.get("before")) and is_hex(entry.get("after"))}


def _dead_target_problems(sides: Sides, check: Check, batch: int, base: _Baseline) -> list[Problem]:
    """The checks of ``ledger verify`` for each counted dead-target row, with batch N at its sides.

    They run on every valid row, so the name check leaves out the same
    files as in ``ledger verify`` (``dead_target_ids``). Only the problems
    of the counted dead-target rows are kept.
    """
    dead = {label for label, row in counted_rows(check.rows, batch)
            if row.get("kind") == "dead-target" and row["mark"] in CUTS}
    if not dead:
        return []
    deep = Check(ledger=check.ledger, place=check.place, rows=list(check.rows))
    baseline.check_baseline(deep)
    base.take(deep.baseline)
    deep.batches = {**batch_entries(check.ledger),
                    batch: {"before": sides.before.tree.tree, "after": sides.after.tree.tree}}
    if deep.baseline is not None:
        deadtarget.check_dead_targets(deep)
    return [p for p in deep.problems if p.row in dead or (p.row is None and deep.baseline is None)]


def _deleted_problems(sides: Sides, check: Check, batch: int, base: _Baseline) -> list[Problem]:
    """A file that the batch deleted outside the run files must hold a test (ruling 34 has one exception)."""
    top = Path(check.place.top)
    folder = run_folder(check.place)
    deleted = [path for path in deleted_paths(top, sides.before.tree, sides.after.tree)
               if not is_run_file(path, folder)]
    if not deleted:
        return []
    known = side_files(top, sides.before)
    if any(path not in known for path in deleted):
        value = base.get()
        if value is not None:
            known |= set(resolve_files(top, check.ledger["base_tree"], value.meta.folder or ".",
                                       value.files.values()).values())
    others = [path for path in deleted if path not in known]
    emptied = _emptied_folder_files(top, sides.after.tree.tree, [path for path in deleted if path in known], others)
    return [Problem(None, f"batch {batch} deletes {one_line(path)}, a file that holds no test: a run never "
                          "deletes production code") for path in others if path not in emptied]


def _emptied_folder_files(top: Path, after_tree: str, tests: Sequence[str], others: Sequence[str]) -> set[str]:
    """Each deleted ``__init__.py`` or ``conftest.py`` of a folder that the batch emptied and removed.

    Ruling 34: the folder does not exist in the after tree, the batch deleted
    at least one test file in it, and each deleted file in it that holds no
    test has one of those two names.
    """
    found = set()
    for path in others:
        parent = PurePosixPath(path).parent.as_posix()
        if PurePosixPath(path).name not in EMPTIED_FOLDER_FILES or parent == ".":
            continue
        inside = parent + "/"
        if not any(test.startswith(inside) for test in tests):
            continue
        if any(other.startswith(inside) and PurePosixPath(other).name not in EMPTIED_FOLDER_FILES for other in others):
            continue
        if tree.rev(top, f"{after_tree}:{parent}") is None:
            found.add(path)
    return found
