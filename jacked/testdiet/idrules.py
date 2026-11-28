"""The rules of the test IDs of one batch: the rows that count, the removals, the additions and the renames.

``jacked.testdiet.reconcile`` calls ``id_problems`` with the two sides of
a batch. The sides are multisets (ruling 38): a removal or an addition is
a change of the count of an ID. The accounting is exact in both ways: each
removal and each arrival of a test has a row of the batch, and each row
explains as many tests as it claims (the round 4 amendments of rulings 46
and 47, and ruling 52).

- Only a row with the status applied and a batch up to N counts. A proposed
  row counts as no row, so its test must still be on the after side. A
  planned row of a later batch is not a problem.
- A row explains only the removals and the arrivals of its own batch
  (ruling 52). The rows of earlier batches are history: a later batch can
  cut a test that they renamed, or restore a test that they deleted, and
  it needs its own row for each test that it removes.
- A row that is not a cut keeps the count of a rename: when its old ID
  loses c tests (before minus after, plus the arrivals that other rows
  claim into that ID), each of its new IDs gains exactly c. A rename cycle
  (a swap) uses the count before the batch. Two or more such rows that
  share one old ID split its loss: each claims the gain of its new IDs,
  one test at least, and the claims add up to the loss.
- A cut row (delete or consolidate) takes the tests of its ID that the
  batch removed, after the claims of the rename rows of that ID; each cut
  row must take one at least. A delete row with ``renamed_to`` keeps the
  count, as a rename row does (R5-3). A consolidate row merges: each
  of its new IDs gains exactly one test, and two or more consolidate rows
  that name one new ID share that test.
- A restore row (retain, with ``restore_reason``) claims the arrivals of
  its ID that are left after the claims of the other rows. There must be
  one at least: the restored test is added in batch N.
- Each new ID of a row of batch N is on the after side. It can be an ID
  that was a test before the batch: the counts decide (R5-2). The test of
  a cut or of a rename of batch N is a test before the batch. A keeper
  must be on the after side (and pass, when the after side is a run).

No rule here reads git or the history store.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from jacked.testdiet.idset import IdSet, Sides
from jacked.testdiet.ledger_model import CUTS, Problem, has_text
from jacked.testdiet.model import one_line
from jacked.testdiet.renamecounts import rename_counts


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
    counted = counted_rows(rows, batch)
    current = [(label, row) for label, row in counted if row["batch"] == batch]
    flow = _Flow(before, after, batch)
    flow.read(current)
    problems = flow.id_lines()
    context = _Batch(number=batch, before=before, after=after, quiet=frozenset(flow.quiet_ids))
    problems += flow.chain_lines  # never quiet: a chain back to the old ID makes the split row quiet too
    for label, row in current:
        if label not in flow.quiet_rows:
            problems += _row_of_the_batch(label, row, context) + flow.row_lines.get(label, [])
    for label, row in counted:
        problems += _keeper_problems(label, row, sides.after, batch)
    for label, row in rows:
        if row["status"] == "proposed" and row["id"] not in after:
            problems.append(Problem(label, f"the row is proposed, so its test {one_line(row['id'])} must stay, "
                                           f"and it is not in the tests after batch {batch}"))
    return problems


@dataclass
class _Flow:
    """The tests that the rows of batch N take from each ID and give to each ID, and the lines of the accounting."""

    before: Counter
    after: Counter
    batch: int
    #: The tests that the rename rows of the batch give to each ID, plus one for an ID that a cut row merges into.
    claimed: Counter = field(default_factory=Counter)
    #: The tests that the rename rows of the batch take away from each ID.
    out: Counter = field(default_factory=Counter)
    cuts: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    restores: dict[str, list[str]] = field(default_factory=dict)
    others: set[str] = field(default_factory=set)
    #: The rename rows that give tests to each ID: (the label, the old ID, the count) of each.
    givers: dict[str, list[tuple[str, str, int]]] = field(default_factory=dict)
    merged: set[str] = field(default_factory=set)
    #: The old IDs of the rename rows of the batch.
    renamed_away: set[str] = field(default_factory=set)
    row_lines: dict[str, list[Problem]] = field(default_factory=dict)
    #: The lines of a split whose claims do not add up to the loss of its old ID.
    split_lines: list[Problem] = field(default_factory=list)
    #: R5-5: the IDs and the rows of a chain through a split, which give no line of their own.
    quiet_ids: set[str] = field(default_factory=set)
    quiet_rows: set[str] = field(default_factory=set)
    #: R5-5: the cause line of each chain, one for each split row. Each quiet ID comes from one, so a quiet batch is
    #: never silent.
    chain_lines: list[Problem] = field(default_factory=list)

    def read(self, current: Sequence[tuple[str, Mapping]]) -> None:
        renames = []
        self.renamed_away = {row["id"] for _, row in current if row["mark"] != "consolidate" and _renames_away(row)}
        for label, row in current:
            test_id = row["id"]
            if row["mark"] == "consolidate" or (row["mark"] in CUTS and not _renames_away(row)):
                self.cuts.setdefault(test_id, []).append((label, row["mark"]))
                self.merged.update(new for new in row.get("renamed_to") or [] if new != test_id)
            elif _renames_away(row):  # R5-3: a delete row with renamed_to keeps the count, as a rename row does
                renames.append((label, row))
            elif _restores(row):
                self.restores.setdefault(test_id, []).append(label)
            else:
                self.others.add(test_id)
        counts = rename_counts([row for _, row in renames], (self.before, self.after), self.merged, set(self.cuts))
        self._chains(renames, set(counts.losses))
        self.claimed.update(self.merged)
        for (label, row), count in zip(renames, counts.counts):
            self.out[row["id"]] += count
            for new in sorted(set(row["renamed_to"]) - {row["id"]}):
                self.claimed[new] += count
                self.givers.setdefault(new, []).append((label, row["id"], count))
            if count < 1 and row["id"] in self.before and row["id"] not in counts.losses:
                self._row(label, f"the row renames the test {one_line(row['id'])}, and no test of that ID is gone "
                                 f"in batch {self.batch}")
        for old, loss in sorted(counts.losses.items()):
            self._split(old, loss, [(label, row, count) for (label, row), count in zip(renames, counts.counts)
                                    if row["id"] == old])

    def _chains(self, renames: Sequence[tuple[str, Mapping]], split: set[str]) -> None:
        """R5-5: a new ID of a split that a row of the batch renames again is no final ID (fails closed).

        The split row gets one line, the cause. The chain (that ID, each row
        that renames an ID of the chain away, and its new IDs) gives no other
        line: its counts mean nothing until the split names the final IDs.
        """
        for label, row in renames:
            for new in sorted(set(row["renamed_to"]) - {row["id"]}) if row["id"] in split else []:
                if new in self.renamed_away:
                    self.chain_lines.append(Problem(label, f"the new ID {one_line(new)} of this row is renamed again "
                                                           f"in batch {self.batch}: a split of the tests of "
                                                           f"{one_line(row['id'])} names the final IDs of its tests"))
                    self.quiet_ids.add(new)
        grown = bool(self.quiet_ids)
        while grown:
            grown = False
            for label, row in renames:
                if row["id"] in self.quiet_ids and label not in self.quiet_rows:
                    self.quiet_rows.add(label)
                    self.quiet_ids.update(set(row["renamed_to"]) - {row["id"]})
                    grown = True

    def _split(self, old: str, loss: int, rows: list[tuple[str, Mapping, int]]) -> None:
        """Ruling 46, amended: rows that are not consolidate and share the old ID ``old`` split its gross loss.

        Each row claims the count that its new IDs gained, and the claims add
        up to the loss. The old ID then loses the loss one time, so its own
        count agrees. A split through a chain has the line of ``_chains`` only.
        """
        total = sum(count for _, _, count in rows)
        if old not in self.cuts:  # with a cut row, out keeps the claims, and the cut rows take the rest (_cut)
            self.out[old] = loss
        chained = any(set(row["renamed_to"]) & self.quiet_ids for _, row, _ in rows)
        if old not in self.cuts and total != loss and not chained:
            keys = [one_line(label) for label, _, _ in rows]
            named = " and ".join(keys) if len(keys) < 3 else ", ".join(keys[:-1]) + f" and {keys[-1]}"
            self.split_lines.append(Problem(None, f"the rows {named} split the tests of {one_line(old)}: they claim "
                                                  f"{_tests(total)}, and batch {self.batch} took {_tests(loss)} of "
                                                  "that ID: a split claims each test of its old ID one time"))

    def _row(self, label: str, text: str) -> None:
        self.row_lines.setdefault(label, []).append(Problem(label, text))

    def id_lines(self) -> list[Problem]:
        """The removal lines, then the arrival lines, by ID; the lines of a row go to ``row_lines``."""
        removals: list[Problem] = []
        arrivals: list[Problem] = []
        names = set(self.before) | set(self.after) | set(self.claimed) | set(self.out) | set(self.cuts)
        for test_id in sorted((names | set(self.restores) | self.others) - self.quiet_ids):
            # The tests that came with the ID in the batch: the count after, minus before, plus those that left.
            arrived = self.after[test_id] - self.before[test_id] + self.out[test_id]
            if test_id in self.cuts and test_id in self.restores:
                for label in self.restores[test_id]:
                    self._row(label, f"the row restores the test {one_line(test_id)}, and a row of batch "
                                     f"{self.batch} cuts it: a batch cuts a test or restores it, not both")
            elif test_id in self.cuts:
                self._cut(test_id, self.claimed[test_id] - arrived)
            elif test_id in self.restores:
                self._restore(test_id, arrived - self.claimed[test_id])
            elif arrived > self.claimed[test_id]:
                arrivals.append(Problem(None, self._arrival_line(test_id, arrived)))
            elif arrived < 0 and not self.claimed[test_id]:  # no row takes or gives a test of the ID
                removals.append(Problem(None, self._removal_line(test_id)))
            elif arrived < self.claimed[test_id]:
                arrivals += self._deficit(test_id, arrived)
        return removals + arrivals + self.split_lines

    def _cut(self, test_id: str, taken: int) -> None:
        """The cut rows of an ID take what the batch removed from it after the claims of its rename rows.

        Each cut row takes one test at least (ruling 46, amended again). A cut
        row whose test is still there, with no other row of its ID, gives the
        old line; else the line says that the other rows claim each test.
        """
        rows = self.cuts[test_id]
        if taken >= len(rows) or not self.before[test_id]:  # R5-5: a row line says "not a test before"
            return
        if taken < 1 and self.after[test_id] and not self.out[test_id] and len(rows) == 1:
            label, mark = rows[0]
            self._row(label, f"the row {_CUT_VERBS[mark]} the test {one_line(test_id)}, and the test is still in the "
                             f"tests after batch {self.batch}")
            return
        # R5-2: the first rows take one test each; each row after them takes nothing, and only that row is refused.
        for label, mark in rows[max(taken, 0):]:
            self._row(label, f"the row {_CUT_VERBS[mark]} the test {one_line(test_id)}, and it takes no test: the "
                             f"other rows of batch {self.batch} claim each test of that ID that the batch took")

    def _restore(self, test_id: str, left: int) -> None:
        """Ruling 47, amended: a restore claims the arrivals of its ID that no other row claims, one at least."""
        if left >= len(self.restores[test_id]):
            return
        rows = len(self.restores[test_id])
        for label in self.restores[test_id]:
            if not self.after[test_id]:
                self._row(label, f"the row restores the test {one_line(test_id)}, and it is not in the tests after "
                                 f"batch {self.batch}")
            elif left < 1:
                self._row(label, f"the row restores the test {one_line(test_id)}, and batch {self.batch} added no "
                                 "test of that ID that another row does not claim: the restored test must be added "
                                 f"in batch {self.batch}")
            else:
                self._row(label, f"the row restores the test {one_line(test_id)}, and batch {self.batch} added "
                                 f"{_tests(left)} of that ID that no other row claims, for {rows} "
                                 f"restore rows: each restored test must be added in batch {self.batch}")

    def _arrival_line(self, test_id: str, arrived: int) -> str:
        claimed = self.claimed[test_id]
        start = (_new(test_id, self.before[test_id], self.after[test_id]) if self.after[test_id] > self.before[test_id]
                 else f"{_tests(arrived)} with the ID {one_line(test_id)} came in")
        if not claimed and test_id not in self.givers and test_id not in self.merged:
            return (f"{start} after batch {self.batch}, and no applied row of batch {self.batch} names it in "
                    "renamed_to or restores it")
        extra = arrived - claimed
        return (f"{start} after batch {self.batch}, and the rows of batch {self.batch} give that ID {claimed}: {extra} "
                f"more {'test has' if extra == 1 else 'tests have'} no row")

    def _deficit(self, test_id: str, arrived: int) -> list[Problem]:
        """The rows give an ID more tests than came in: a line of the one rename row that gives it, or of the ID.

        When the ID is not after the batch, a line of the row already says why
        ("not in the tests after"), so this gives none; so does a merge that
        the static rule refuses.
        """
        if not self.after[test_id]:
            return []
        givers = self.givers.get(test_id, [])
        if givers and (len(givers) > 1 or test_id in self.merged):
            return []  # a merge with a row that is not consolidate: the static rule of ruling 46 gives the one line
        if len(givers) == 1:
            label, old, count = givers[0]
            self._row(label, f"the row renames {_tests(count)} of {one_line(old)} away, so its new ID "
                             f"{one_line(test_id)} must gain {count} in batch {self.batch}, and it gained {arrived}: "
                             "a rename keeps the count of its tests, and only a consolidate row can merge tests")
            return []
        return [Problem(None, f"the rows of batch {self.batch} give the ID {one_line(test_id)} "
                              f"{_tests(self.claimed[test_id])}, and {arrived} came in")]

    def _removal_line(self, test_id: str) -> str:
        why = (f"its applied row of batch {self.batch} does not cut it or give it a new ID" if test_id in self.others
               else f"no applied delete, consolidate or rename row of batch {self.batch} names it")
        return f"{_gone(test_id, self.before[test_id], self.after[test_id])} after batch {self.batch}, and {why}"


#: The verb of a cut row in its problem line.
_CUT_VERBS = {"delete": "deletes", "consolidate": "consolidates"}


@dataclass(frozen=True)
class _Batch:
    """The sides of batch ``number`` as counts, read one time for the rules of each of its rows."""

    number: int
    before: Counter
    after: Counter
    #: The IDs of a chain through a split (``_Flow.quiet_ids``): their "not in the tests after" line is no cause.
    quiet: frozenset[str] = frozenset()


def _row_of_the_batch(label: str, row: Mapping, context: _Batch) -> list[Problem]:
    """The rules of one counted row of batch N that read the row alone: its own test and its new IDs.

    The test of a cut or of a rename must be a test before the batch (spec
    M1). A new ID of ``renamed_to`` must be on the after side. A row cannot
    name its own test in ``renamed_to``. The counts (a cut that takes no test, a rename that
    does not keep its count, a restore with no arrival) are ``_Flow``.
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
        if new not in after and new not in context.quiet:
            problems.append(Problem(label, f"the new ID {one_line(new)} of renamed_to is not in the tests after "
                                           f"batch {batch}"))
    return problems


def _tests(count: int) -> str:
    """``1 test`` or ``N tests``.

    >>> _tests(1), _tests(3)
    ('1 test', '3 tests')
    """
    return f"{count} test{'' if count == 1 else 's'}"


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
