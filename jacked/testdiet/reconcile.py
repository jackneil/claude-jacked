"""The ID check of one batch: the tests that the batch removed, renamed or added must match the rows of the ledger.

``jacked tests ids`` (``jacked.testdiet.collect.ids_command``) calls
``reconcile`` with the two sides of a batch (``jacked.testdiet.idset``).
The rules:

- The before side of batch 1 holds each test ID of the baseline run
  (ruling 40): a narrower selection hides a removal.
- The static rules of ``ledger verify`` (``ledger_rows.check_static``)
  for each counted row and for the ledger (R2-3).
- The rules of the test IDs (``jacked.testdiet.idrules``): the counted
  rows, the removals, the additions and the renames.
- A runner whose listing omits skipped tests (``ids.LISTING_OMITS_SKIPPED``)
  has run refs only, from batch 1 on: ``idset.id_set`` refuses its
  collections (ruling 37).
- A counted dead-target row gets the checks of ``ledger verify`` for its
  form, with the before tree of batch N as the tree of its batch.
- The deletion rules (``jacked.testdiet.deletions``): a run never deletes
  production code.
- The privacy of each row of the ledger and of each proof patch
  (``ledger_rows.privacy_problems``, ``ledger_proofs.patch_privacy_problems``):
  the full check, the login too, on the machine that records the run. The
  counted-row rule never filters a privacy problem.
- The rename gate of a protected test (``jacked.testdiet.renamegate``): a
  rename of a protected test that changes more than its name (its body, or
  the cases that the runs show) needs the approval of a cut.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path

from jacked.testdiet import baseline, deadtarget, ledger_proofs, ledger_rows, privacy, renamegate, store
from jacked.testdiet.deletions import deleted_problems
from jacked.testdiet.idrules import counted_rows, id_problems
from jacked.testdiet.idset import Sides
from jacked.testdiet.ledger import parse_batches
from jacked.testdiet.ledger_model import CUTS, Check, LedgerPlace, Problem
from jacked.testdiet.model import error_text, one_line
from jacked.testdiet.public_words import with_public

logger = logging.getLogger(__name__)


def reconcile(sides: Sides, ledger: Mapping, batch: int, place: LedgerPlace) -> list[Problem]:
    """Return each problem of batch ``batch`` with the two sides ``sides``. An empty list means a pass.

    It never raises: a check that cannot run is a problem too.
    """
    return check_batch(sides, ledger, batch, place)[0]


def check_batch(sides: Sides, ledger: Mapping, batch: int,
                place: LedgerPlace) -> tuple[list[Problem], baseline.Baseline | None]:
    """``reconcile``, and the baseline that a check read (None when no check read it).

    ``ids`` gives that baseline to the writer of the evidence, so it reads
    the baseline one time.
    """
    check = Check(ledger=ledger, place=place, full_privacy=True)  # ids writes the ledger: the full privacy check
    found: list[Problem] = []
    base = _Baseline(place, ledger, sides.runs)
    try:
        found += rule_problems(check, sides, batch, Path(place.top))
        # The full privacy check of every proof patch, on the machine that records them.
        machine = with_public(privacy.machine_values(), place.top, ledger.get("base_tree"))
        found += ledger_proofs.patch_privacy_problems(Path(place.ledger_dir), machine)
        found += _baseline_coverage(sides, batch, base)
        found += _dead_target_problems(sides, check, batch, base) + deleted_problems(sides, check, batch, base.get)
        found += renamegate.rename_problems(renamegate.GateRun(place, ledger, sides, batch), check.rows)
    except Exception as exc:  # noqa: BLE001 -- a check that cannot run fails the batch, never a traceback
        logger.debug("reconcile: a check stopped", exc_info=True)
        found.append(Problem(None, f"a check of the batch stopped ({error_text(exc)}), so batch {batch} "
                                   "is not checked"))
    return base.problems + found, base.value


def rule_problems(check: Check, sides: Sides, batch: int, top: Path) -> list[Problem]:
    """The rules of batch ``batch`` that read only the ledger and the two sides: no git and no history store.

    They are the static rules of ``ledger verify`` for the rows that count
    at the batch (``_static_problems``), one line for each row that cannot
    be read, and the accounting of the test IDs (``idrules.id_problems``).
    ``top`` is the top of the work tree, for the path rules of the static
    check. The call adds the valid rows to ``check.rows``.
    """
    ledger_rows.check_static(check, top)
    return _static_problems(check, batch) + _unread_rows(check.ledger, check.rows) + id_problems(sides, check.rows,
                                                                                                 batch)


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


def _static_problems(check: Check, batch: int) -> list[Problem]:
    """R2-3: the problems of ``ledger_rows.check_static`` for the rows that count at batch N, and of the ledger.

    So a counted row that breaks a rule of ``ledger verify`` (a protected
    cut that is not proposed, an empty evidence field) fails its batch, and
    does not wait for the last ``ledger verify``. No static rule needs a
    thing that is made after ``ids``: each reads only the row or the ledger,
    so a batch fixes it before its after commit. The rows of a later batch
    and the proposed rows are left to ``ledger verify``, except for a privacy
    problem (``check.private``): ``ids`` writes the ledger, so each row counts.
    """
    counted = {label for label, _ in counted_rows(check.rows, batch)}
    return [problem for problem in check.problems
            if problem.row is None or problem.row in counted or problem in check.private]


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
    value = base.get()  # one read for the batch; a baseline that cannot load has its one line (R2-9)
    if value is None:
        return []
    deep = Check(ledger=check.ledger, place=check.place, rows=list(check.rows),
                 runs=None if sides.runs is None else list(sides.runs))
    baseline.check_with_baseline(deep, value)
    raw = check.ledger.get("batches")
    deep.batches = {**parse_batches(raw if isinstance(raw, Mapping) else {})[0],
                    batch: {"before": sides.before.tree.tree, "after": sides.after.tree.tree}}
    deadtarget.check_dead_targets(deep)
    return [p for p in deep.problems if p.row in dead]
