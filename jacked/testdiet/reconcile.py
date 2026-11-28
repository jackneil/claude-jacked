"""The ID check of one batch: the tests that the batch removed, renamed or added must match the rows of the ledger.

``jacked tests ids`` (``jacked.testdiet.collect.ids_command``) calls
``reconcile`` with the two sides of a batch (``jacked.testdiet.idset``).
The rules:

- The before side of batch 1 holds each test ID of the baseline run
  (ruling 40): a narrower selection hides a removal.
- Only a row with the status applied and a batch up to N counts. A proposed
  row counts as no row, so its test must still be on the after side. A
  planned row of a later batch is not a problem.
- Each test that the batch removed needs a counted delete or consolidate
  row, or a counted row that renames it. The newest counted row of its ID
  decides, so a delete row of an earlier batch does not explain a removal
  after a restore, or after a later row gave the ID to another test.
- The sides are multisets (ruling 38): a removal or an addition is a change
  of the count of an ID.
- Each test that the batch added is a new ID of a row of batch N, or the
  test of a retain row of batch N that restores it (``restore_reason``).
  Each new ID of a row of batch N is on the after side, and it is new: not
  a test before the batch, unless a row of the batch renames that test away
  too. The rows of earlier batches are history: a later batch can cut a
  test that they renamed, or restore a test that they deleted.
- The test of a cut or of a rename of batch N is a test before the batch.
  A cut row of batch N whose test is on the after side, with no test of its
  ID removed, is a problem. So is a keeper that is not on the after side
  (or did not pass, when the after side is a run).
- A runner whose listing omits skipped tests (``ids.LISTING_OMITS_SKIPPED``)
  has run refs only, from batch 1 on: ``idset.id_set`` refuses its
  collections (ruling 37).
- A counted dead-target row gets the checks of ``ledger verify`` for its
  form, with the before tree of batch N as the tree of its batch.
- A file that the batch deleted outside the run files must hold a test of
  the before side or of the baseline: a run never deletes production code.
  The one exception is an ``__init__.py`` or a ``conftest.py`` of a folder
  that the batch emptied of its tests and removed (ruling 34).
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from jacked.testdiet import baseline, deadtarget, ids, ledger_rows, store, tree
from jacked.testdiet.idset import IdSet, Sides, deleted_paths, side_files
from jacked.testdiet.ledger import parse_batches, run_folder
from jacked.testdiet.ledger_model import (
    CUTS,
    Check,
    LedgerPlace,
    Problem,
    has_text,
    baseline_files,
    is_run_file,
)
from jacked.testdiet.model import SCRIPT_FILE_RE, error_text, git_name, one_line

logger = logging.getLogger(__name__)

#: The files that a batch can delete with a folder that it emptied of its tests (ruling 34).
EMPTIED_FOLDER_FILES = ("__init__.py", "conftest.py")


def reconcile(sides: Sides, ledger: Mapping, batch: int, place: LedgerPlace) -> list[Problem]:
    """Return each problem of batch ``batch`` with the two sides ``sides``. An empty list means a pass.

    It never raises: a check that cannot run is a problem too.
    """
    check = Check(ledger=ledger, place=place)
    found: list[Problem] = []
    base = _Baseline(place, ledger, sides.runs)
    try:
        ledger_rows.check_static(check, Path(place.top))
        found += _unread_rows(ledger, check.rows) + _baseline_coverage(sides, batch, base)
        dead = _dead_target_problems(sides, check, batch, base)
        found += id_problems(sides, check.rows, batch)
        found += dead + _deleted_problems(sides, check, batch, base)
    except Exception as exc:  # noqa: BLE001 -- a check that cannot run fails the batch, never a traceback
        logger.debug("reconcile: a check stopped", exc_info=True)
        found.append(Problem(None, f"a check of the batch stopped ({error_text(exc)}), so batch {batch} "
                                   "is not checked"))
    return base.problems + found


class _Baseline:
    """The baseline of the ledger: read at most one time, with at most one problem line when it is missing."""

    def __init__(self, place: LedgerPlace, ledger: Mapping, runs: Sequence | None = None) -> None:
        self.place, self.ledger, self.runs = place, ledger, runs
        self.read = False
        self.value: baseline.Baseline | None = None
        self.problems: list[Problem] = []

    def get(self) -> baseline.Baseline | None:
        if not self.read:
            self.read = True
            runs = store.read_runs(self.place.store) if self.runs is None else self.runs
            self.value, reason = baseline.load_baseline(self.place.store, self.ledger, runs)
            if self.value is None:
                self.problems.append(Problem(None, f"{reason}, so ids cannot read the baseline that this batch "
                                                   "needs"))
        return self.value

    def take(self, value: baseline.Baseline | None) -> None:
        """Keep a baseline that ``baseline.check_baseline`` read; its own line says why when it is None."""
        self.read, self.value = True, value


def _baseline_coverage(sides: Sides, batch: int, base: _Baseline) -> list[Problem]:
    """Ruling 40: the before side of batch 1 holds each test ID of the baseline run.

    A narrower selection hides each removal outside it, and batch 1 pins its
    command for each later batch (``id_command_sha``). The baseline is read
    at batch 1; when it cannot be read, its own line fails the batch.
    """
    if batch != 1:
        return []
    value = base.get()
    if value is None:
        return []
    missing = sorted(test_id for test_id in value.states if test_id not in sides.before.ids)
    # A skipped test can be missing from a listing (a module that pytest skips at import has a JUnit test
    # and no listing line): a run ref shows it, so that line names run refs (rulings 37 and 40).
    skipped = [test_id for test_id in missing if baseline.state_of(value.states[test_id]) == "skipped"]
    narrow = [test_id for test_id in missing if test_id not in skipped]
    problems = []
    if narrow:
        problems.append(Problem(None, f"the before side of batch 1 lacks {_ids_count(narrow)} of the baseline run, "
                                      f"such as {one_line(narrow[0])}: use the selection of the full gate, because a "
                                      "narrower selection hides a removal"))
    if skipped:
        problems.append(Problem(None, f"the before side of batch 1 lacks {_ids_count(skipped)} "
                                      f"{'that is' if len(skipped) == 1 else 'that are'} skipped in the baseline run, "
                                      f"such as {one_line(skipped[0])}: a listing can omit a skipped test (a module "
                                      "that pytest skips at import, for example), so use the run IDs of the two gates "
                                      "as the refs (jacked tests run --kind full)"))
    return problems


def _ids_count(test_ids: Sequence[str]) -> str:
    return f"{len(test_ids)} test ID" + ("" if len(test_ids) == 1 else "s")


def counted_rows(rows: Sequence[tuple[str, Mapping]], batch: int) -> list[tuple[str, Mapping]]:
    """The rows that count for batch ``batch``: the status applied, and a batch from 1 to ``batch``."""
    return [(label, row) for label, row in rows
            if row["status"] == "applied" and isinstance(row.get("batch"), int) and row["batch"] <= batch]


def id_problems(sides: Sides, rows: Sequence[tuple[str, Mapping]], batch: int) -> list[Problem]:
    """The rules of the test IDs, on the valid rows ``rows`` (``Check.rows``). No git, no store.

    The sides are multisets (ruling 38): a removal or an addition is a change
    of the count of an ID, so one test of two with one title counts too.
    """
    before, after = sides.before.ids, sides.after.ids
    removed, added = before - after, after - before
    counted = counted_rows(rows, batch)
    current = [(label, row) for label, row in counted if row["batch"] == batch]
    problems: list[Problem] = []
    newest = _newest_rows(counted)
    arrived = _newest_arrivals(counted)
    for test_id in sorted(removed):
        rows_of = newest.get(test_id)
        came = arrived.get(test_id)
        if rows_of is not None and came is not None and came >= rows_of[0]["batch"]:
            problems.append(Problem(None, f"{_gone(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and a row of batch {came} gave it as a new ID after its newest applied "
                                          f"row (batch {rows_of[0]['batch']}): it needs a new delete, consolidate or "
                                          "rename row"))
        elif rows_of is None:
            problems.append(Problem(None, f"{_gone(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and no applied delete, consolidate or rename row of batch {batch} or "
                                          "before names it"))
        elif not all(row["mark"] in CUTS or _renames_away(row) for row in rows_of):
            problems.append(Problem(None, f"{_gone(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and its newest applied row (batch {rows_of[0]['batch']}) does not cut "
                                          "it or give it a new ID"))
    targets = {new for _, row in current for new in row.get("renamed_to") or []}
    restored = {row["id"] for _, row in current if _restores(row)}
    for test_id in sorted(added):
        if test_id not in targets and test_id not in restored:
            problems.append(Problem(None, f"{_new(test_id, before[test_id], after[test_id])} after batch {batch}, "
                                          f"and no applied row of batch {batch} names it in renamed_to or restores "
                                          "it"))
    renames = [row for _, row in current if row.get("renamed_to")]
    context = _Batch(number=batch, before=before, after=after, removed=removed,
                     # A row renames its test away only when it names other IDs: X -> [X] renames nothing.
                     departures=Counter(row["id"] for row in renames if _renames_away(row)))
    arrivals = Counter(new for row in renames for new in row["renamed_to"])
    for new, count in sorted(arrivals.items()):
        if 0 < after[new] < count:
            problems.append(Problem(None, f"{count} rows of batch {batch} give the new ID {one_line(new)}, and "
                                          f"{after[new]} test{'' if after[new] == 1 else 's'} "
                                          f"{'has' if after[new] == 1 else 'have'} it after the batch"))
    for label, row in current:
        problems += _row_of_the_batch(label, row, context)
    for label, row in counted:
        problems += _keeper_problems(label, row, sides.after, batch)
    for label, row in rows:
        if row["status"] == "proposed" and row["id"] not in after:
            problems.append(Problem(label, f"the row is proposed, so its test {one_line(row['id'])} must stay, "
                                           f"and it is not in the tests after batch {batch}"))
    return problems


#: The verb of a cut row in its problem line.
_CUT_VERBS = {"delete": "deletes", "consolidate": "consolidates"}


@dataclass(frozen=True)
class _Batch:
    """The sides of batch ``number`` as counts, read one time for the rules of each of its rows."""

    number: int
    before: Counter
    after: Counter
    removed: Counter
    #: The tests of each ID that a row of the batch renames away to other IDs.
    departures: Counter


def _row_of_the_batch(label: str, row: Mapping, context: _Batch) -> list[Problem]:
    """The rules of one counted row of batch N: its own test, its new IDs, its restore and its cut.

    The test of a cut or of a rename must be a test before the batch (spec
    M1). A new ID of ``renamed_to`` must be new: not a test before the
    batch, unless rows of the batch rename each test of that ID away too (a
    chain of renames, spec F2). A row cannot name its own test in
    ``renamed_to``. A cut row whose test is still there, with no test of
    its ID removed, is a problem; the rows of earlier batches are history
    (ruling 38: one test of two with one ID can stay).
    """
    before, after, batch = context.before, context.after, context.number
    test_id, problems = row["id"], []
    renames = bool(row.get("renamed_to"))
    if (row["mark"] in CUTS or renames) and test_id not in before:
        verb = "cuts" if row["mark"] in CUTS else "renames"
        problems.append(Problem(label, f"the row {verb} the test {one_line(test_id)}, and it is not a test before "
                                       f"batch {batch}"))
    if test_id in (row.get("renamed_to") or []):
        problems.append(Problem(label, f"the row names its own test {one_line(test_id)} in renamed_to: a rename "
                                       "gives a test a new ID"))
    for new in row.get("renamed_to") or []:
        if new == test_id:
            continue
        if new not in after:
            problems.append(Problem(label, f"the new ID {one_line(new)} of renamed_to is not in the tests after "
                                           f"batch {batch}"))
        if before[new] > context.departures[new]:
            problems.append(Problem(label, f"the new ID {one_line(new)} of renamed_to was already a test before "
                                           f"batch {batch}: a rename gives a test a new ID"))
    if _restores(row) and test_id not in after:
        problems.append(Problem(label, f"the row restores the test {one_line(test_id)}, and it is not in the tests "
                                       f"after batch {batch}"))
    if row["mark"] in CUTS and test_id in after and not context.removed[test_id]:
        problems.append(Problem(label, f"the row {_CUT_VERBS[row['mark']]} the test {one_line(test_id)}, and the "
                                       f"test is still in the tests after batch {batch}"))
    return problems


def _gone(test_id: str, before: int, after: int) -> str:
    """The start of the line of a removal: one test, every test of an ID, or some of them.

    >>> _gone("a", 1, 0), _gone("a", 2, 1), _gone("a", 3, 0)
    ('the test a is gone', '1 of the 2 tests with the ID a is gone', 'the 3 tests with the ID a are gone')
    """
    name, gone = one_line(test_id), before - after
    if before == 1:
        return f"the test {name} is gone"
    if after == 0:
        return f"the {before} tests with the ID {name} are gone"
    return f"{gone} of the {before} tests with the ID {name} {'is' if gone == 1 else 'are'} gone"


def _new(test_id: str, before: int, after: int) -> str:
    """The start of the line of an addition: a new test, new tests of one ID, or more tests of an ID.

    >>> _new("a", 0, 1), _new("a", 0, 2), _new("a", 1, 2)
    ('the test a is new', '2 tests with the ID a are new', '1 more test has the ID a')
    """
    name, more = one_line(test_id), after - before
    if before == 0:
        return f"the test {name} is new" if after == 1 else f"{after} tests with the ID {name} are new"
    return f"{more} more test{'' if more == 1 else 's'} {'has' if more == 1 else 'have'} the ID {name}"


def _newest_rows(counted: Sequence[tuple[str, Mapping]]) -> dict[str, list[Mapping]]:
    """The counted rows of each test ID that have its newest batch: they decide what a removal means.

    A delete row of batch 1 does not explain a removal after a restore of
    batch 2. A delete row of batch 1 does explain the removal of the second
    test of two with one ID in batch 2 (ruling 38), because it is still the
    newest row of that ID.
    """
    found: dict[str, list[Mapping]] = {}
    for _, row in counted:
        rows = found.setdefault(row["id"], [])
        if rows and rows[0]["batch"] < row["batch"]:
            rows.clear()
        if not rows or rows[0]["batch"] == row["batch"]:
            rows.append(row)
    return found


def _newest_arrivals(counted: Sequence[tuple[str, Mapping]]) -> dict[str, int]:
    """The newest batch in which a counted row gave each ID as a new ID (``renamed_to``, a self-rename left out).

    An ID that came back that way is a new test: the older rows of the ID
    do not explain its removal.
    """
    found: dict[str, int] = {}
    for _, row in counted:
        if _renames_away(row):
            for new in row["renamed_to"]:
                found[new] = max(found.get(new, 0), row["batch"])
    return found


def _renames_away(row: Mapping) -> bool:
    """True when the row gives its test other IDs: a row that names its own test renames nothing."""
    renamed_to = row.get("renamed_to") or []
    return bool(renamed_to) and row["id"] not in renamed_to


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
    deep = Check(ledger=check.ledger, place=check.place, rows=list(check.rows),
                 runs=None if sides.runs is None else list(sides.runs))
    baseline.check_baseline(deep)
    base.take(deep.baseline)
    raw = check.ledger.get("batches")
    deep.batches = {**parse_batches(raw if isinstance(raw, Mapping) else {})[0],
                    batch: {"before": sides.before.tree.tree, "after": sides.after.tree.tree}}
    if deep.baseline is not None:
        deadtarget.check_dead_targets(deep)
    return [p for p in deep.problems if p.row in dead or (p.row is None and deep.baseline is None)]


def _deleted_problems(sides: Sides, check: Check, batch: int, base: _Baseline) -> list[Problem]:
    """A file that the batch deleted outside the run files must be a test file (ruling 34 has one exception).

    A test file holds a test of the before side or of the baseline, and no
    in-source test (ruling 39): a file whose tests are in-source unit tests
    (``ids.in_source``, or ``ids.VITEST_IN_SOURCE`` in its body) holds
    production code. The baseline is read for each batch that deletes a
    file: a nextest collection names no file, and the baseline does.
    """
    top = Path(check.place.top)
    folder = run_folder(check.place)
    deleted = [path for path in deleted_paths(top, sides.before.tree, sides.after.tree)
               if not is_run_file(path, folder)]
    if not deleted:
        return []
    known = side_files(top, sides.before)
    source = side_files(top, sides.before, in_source=True)
    value = base.get()
    if value is not None:
        by_id = baseline_files(top, check.ledger["base_tree"], value)
        known |= set(by_id.values())
        source |= {path for test_id, path in by_id.items() if ids.in_source(value.meta.runner or "", test_id)}
    source |= _vitest_in_source(top, sides.before.tree.tree, [path for path in deleted if path in known])
    others = [path for path in deleted if path not in known]
    emptied = _emptied_folder_files(top, sides.after.tree.tree, [path for path in deleted if path in known], others)
    problems = [Problem(None, f"batch {batch} deletes {one_line(path)}, a file whose tests are in-source unit "
                              "tests: it holds production code, so a batch edits it and never deletes it")
                for path in deleted if path in known and path in source]
    return problems + [Problem(None, f"batch {batch} deletes {one_line(path)}, a file that holds no test: a run "
                                     "never deletes production code") for path in others if path not in emptied]


def _vitest_in_source(top: Path, tree_hash: str, paths: Sequence[str]) -> set[str]:
    """Each script file of ``paths`` whose body in ``tree_hash`` holds ``ids.VITEST_IN_SOURCE``: one git grep."""
    scripts = [path for path in paths if SCRIPT_FILE_RE.search(path)]
    if not scripts:
        return set()
    code, out = tree.git(top, "grep", "-z", "-l", "-F", "-e", ids.VITEST_IN_SOURCE, tree_hash, "--",
                         *(f":(literal){path}" for path in scripts))
    if code not in (0, 1):  # 1: no file holds the text
        raise tree.TreeError(f"git grep exited with {code}")
    prefix = f"{tree_hash}:"
    return {name[len(prefix):] for name in (git_name(item) for item in out.split(b"\0") if item)
            if name.startswith(prefix)}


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
