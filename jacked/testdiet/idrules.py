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
  (a swap) uses the count before the batch.
- A cut row (delete or consolidate) takes the tests of its ID that the
  batch removed; it must take one at least. A consolidate row merges: each
  of its new IDs gains exactly one test, and two or more consolidate rows
  that name one new ID share that test.
- A restore row (retain, with ``restore_reason``) claims the arrivals of
  its ID that are left after the claims of the other rows. There must be
  one at least: the restored test is added in batch N.
- Each new ID of a row of batch N is on the after side, and it is new: not
  a test before the batch, unless rows of the batch rename its tests away
  too. The test of a cut or of a rename of batch N is a test before the
  batch. A keeper must be on the after side (and pass, when the after side
  is a run).

No rule here reads git or the history store.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from jacked.testdiet.idset import IdSet, Sides
from jacked.testdiet.ledger_model import CUTS, Problem, has_text
from jacked.testdiet.model import one_line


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
    context = _Batch(number=batch, before=before, after=after, departures=flow.out)
    for label, row in current:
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
    row_lines: dict[str, list[Problem]] = field(default_factory=dict)

    def read(self, current: Sequence[tuple[str, Mapping]]) -> None:
        renames = []
        for label, row in current:
            test_id = row["id"]
            if row["mark"] in CUTS:
                self.cuts.setdefault(test_id, []).append((label, row["mark"]))
                self.merged.update(new for new in row.get("renamed_to") or [] if new != test_id)
            elif _renames_away(row):
                renames.append((label, row))
            elif _restores(row):
                self.restores.setdefault(test_id, []).append(label)
            else:
                self.others.add(test_id)
        counts = _rename_counts([row for _, row in renames], self.before, self.after, self.merged)
        self.claimed.update(self.merged)
        for (label, row), count in zip(renames, counts):
            # The old ID loses its gross loss one time, however many rows name it (each row claims all of it).
            self.out[row["id"]] = max(self.out[row["id"]], count)
            for new in sorted(set(row["renamed_to"]) - {row["id"]}):
                self.claimed[new] += count
                self.givers.setdefault(new, []).append((label, row["id"], count))
            if count < 1 and row["id"] in self.before:
                self._row(label, f"the row renames the test {one_line(row['id'])}, and no test of that ID is gone "
                                 f"in batch {self.batch}")

    def _row(self, label: str, text: str) -> None:
        self.row_lines.setdefault(label, []).append(Problem(label, text))

    def id_lines(self) -> list[Problem]:
        """The removal lines, then the arrival lines, by ID; the lines of a row go to ``row_lines``."""
        removals: list[Problem] = []
        arrivals: list[Problem] = []
        names = set(self.before) | set(self.after) | set(self.claimed) | set(self.out) | set(self.cuts)
        for test_id in sorted(names | set(self.restores) | self.others):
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
        return removals + arrivals

    def _cut(self, test_id: str, taken: int) -> None:
        """The cut rows of an ID take the tests that the batch removed from it: one at least."""
        if taken < 1 and self.after[test_id]:
            for label, mark in self.cuts[test_id]:
                self._row(label, f"the row {_CUT_VERBS[mark]} the test {one_line(test_id)}, and the test is still in "
                                 f"the tests after batch {self.batch}")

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
                self._row(label, f"the row restores the test {one_line(test_id)}, and batch {self.batch} added {left} "
                                 f"test{'' if left == 1 else 's'} of that ID that no other row claims, for {rows} "
                                 f"restore rows: each restored test must be added in batch {self.batch}")

    def _arrival_line(self, test_id: str, arrived: int) -> str:
        claimed = self.claimed[test_id]
        start = (_new(test_id, self.before[test_id], self.after[test_id]) if self.after[test_id] > self.before[test_id]
                 else f"{arrived} test{'' if arrived == 1 else 's'} with the ID {one_line(test_id)} came in")
        if not claimed and test_id not in self.givers and test_id not in self.merged:
            return (f"{start} after batch {self.batch}, and no applied row of batch {self.batch} names it in "
                    "renamed_to or restores it")
        extra = arrived - claimed
        return (f"{start} after batch {self.batch}, and the rows of batch {self.batch} give that ID {claimed}: {extra} "
                f"more {'test has' if extra == 1 else 'tests have'} no row")

    def _deficit(self, test_id: str, arrived: int) -> list[Problem]:
        """The rows give an ID more tests than came in: a line of the one rename row that gives it, or of the ID.

        When the ID is not after the batch, or was a test before it, a line
        of the row already says why ("not in the tests after", "already a
        test before"), so this gives none; so does a merge that the static
        rule refuses.
        """
        if not self.after[test_id] or self.before[test_id] > self.out[test_id]:
            return []
        givers = self.givers.get(test_id, [])
        if givers and (len(givers) > 1 or test_id in self.merged):
            return []  # a merge with a row that is not consolidate: the static rule of ruling 46 gives the one line
        if len(givers) == 1:
            label, old, count = givers[0]
            self._row(label, f"the row renames {count} tests of {one_line(old)} away, so its new ID "
                             f"{one_line(test_id)} must gain {count} in batch {self.batch}, and it gained {arrived}: "
                             "a rename keeps the count of its tests, and only a consolidate row can merge tests")
            return []
        return [Problem(None, f"the rows of batch {self.batch} give the ID {one_line(test_id)} "
                              f"{self.claimed[test_id]} tests, and {arrived} came in")]

    def _removal_line(self, test_id: str) -> str:
        why = (f"its applied row of batch {self.batch} does not cut it or give it a new ID" if test_id in self.others
               else f"no applied delete, consolidate or rename row of batch {self.batch} names it")
        return f"{_gone(test_id, self.before[test_id], self.after[test_id])} after batch {self.batch}, and {why}"


def _rename_counts(renames: Sequence[Mapping], before: Counter, after: Counter, merged: set[str]) -> list[int]:
    """The count c of each rename row: the gross loss of its old ID; a row on a rename cycle uses the count before.

    The gross loss is before minus after, plus the tests that other rows of
    the batch claim into the ID (the counts of the renames into it, and one
    for a merge into it). A count below zero gives nothing.

    >>> _rename_counts([{"id": "a", "renamed_to": ["b"]}, {"id": "b", "renamed_to": ["a"]}],
    ...                Counter(a=1, b=1), Counter(a=1, b=1), set())
    [1, 1]
    >>> _rename_counts([{"id": "a", "renamed_to": ["c"]}, {"id": "b", "renamed_to": ["a"]}],
    ...                Counter(a=1, b=1), Counter(a=1, c=1), set())
    [1, 1]
    """
    olds = [row["id"] for row in renames]
    news = [set(row["renamed_to"]) - {row["id"]} for row in renames]
    into: dict[str, list[int]] = {}
    for index, targets in enumerate(news):
        for new in targets:
            into.setdefault(new, []).append(index)
    by_old: dict[str, list[int]] = {}
    for index, old in enumerate(olds):
        by_old.setdefault(old, []).append(index)
    following = [[later for new in news[index] for later in by_old.get(new, [])] for index in range(len(renames))]

    def on_a_cycle(start: int) -> bool:
        seen: set[int] = set()
        stack = list(following[start])
        while stack:
            index = stack.pop()
            if index == start:
                return True
            if index not in seen:
                seen.add(index)
                stack.extend(following[index])
        return False

    cycle = [on_a_cycle(index) for index in range(len(renames))]
    found: dict[int, int] = {}

    def count(index: int) -> int:
        if index not in found:
            old = olds[index]
            if cycle[index]:
                found[index] = before[old]
            else:  # not on a cycle, so no row that gives into ``old`` comes back to this row
                inflow = sum(count(giver) for giver in into.get(old, [])) + (1 if old in merged else 0)
                found[index] = max(before[old] - after[old] + inflow, 0)
        return found[index]

    return [count(index) for index in range(len(renames))]


#: The verb of a cut row in its problem line.
_CUT_VERBS = {"delete": "deletes", "consolidate": "consolidates"}


@dataclass(frozen=True)
class _Batch:
    """The sides of batch ``number`` as counts, read one time for the rules of each of its rows."""

    number: int
    before: Counter
    after: Counter
    #: The tests of each ID that the rename rows of the batch take away to other IDs (``_Flow.out``).
    departures: Counter


def _row_of_the_batch(label: str, row: Mapping, context: _Batch) -> list[Problem]:
    """The rules of one counted row of batch N that read the row alone: its own test and its new IDs.

    The test of a cut or of a rename must be a test before the batch (spec
    M1). A new ID of ``renamed_to`` must be new: not a test before the
    batch, unless rows of the batch rename each test of that ID away too (a
    chain of renames, spec F2). A row cannot name its own test in
    ``renamed_to``. The counts (a cut that takes no test, a rename that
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
        if new not in after:
            problems.append(Problem(label, f"the new ID {one_line(new)} of renamed_to is not in the tests after "
                                           f"batch {batch}"))
        if before[new] > context.departures[new]:
            problems.append(Problem(label, f"the new ID {one_line(new)} of renamed_to was already a test before "
                                           f"batch {batch}: a rename gives a test a new ID"))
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
