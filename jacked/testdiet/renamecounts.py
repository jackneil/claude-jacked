"""The count c of each rename row of a batch: ruling 46 as amended in round 4 (``idrules`` uses it).

A row that is not consolidate keeps the count of a rename: when its old ID
loses c tests, each of its new IDs gains exactly c. Two or more such rows
that share one old ID split its loss. No rule here reads git or the store.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class RenameCounts:
    """The count c of each rename row, and the gross loss of each old ID that two or more of the rows share."""

    counts: list[int]
    losses: dict[str, int]


def rename_counts(renames: Sequence[Mapping], sides: tuple[Counter, Counter], merged: set[str],
                  cut: set[str]) -> RenameCounts:
    """The count c of each rename row: the gross loss of its old ID; a row on a rename cycle uses the count before.

    The gross loss is before minus after, plus the tests that other rows of
    the batch claim into the ID (the counts of the renames into it, and one
    for a merge into it). A count below zero gives nothing. Two or more rows
    that share one old ID split its loss (ruling 46, amended): each claims
    the gain of its new IDs (the smallest one), and ``losses`` holds the
    gross loss of that old ID for the check of the sum. A rename row of an
    old ID in ``cut`` (an ID that a cut row of the batch names) claims the
    gain of its new IDs too: the cut rows take the rest of the loss.

    >>> rename_counts([{"id": "a", "renamed_to": ["b"]}, {"id": "b", "renamed_to": ["a"]}],
    ...                (Counter(a=1, b=1), Counter(a=1, b=1)), set(), set()).counts
    [1, 1]
    >>> rename_counts([{"id": "a", "renamed_to": ["c"]}, {"id": "b", "renamed_to": ["a"]}],
    ...                (Counter(a=1, b=1), Counter(a=1, c=1)), set(), set()).counts
    [1, 1]
    >>> rename_counts([{"id": "a", "renamed_to": ["x"]}, {"id": "a", "renamed_to": ["y"]}],
    ...                (Counter(a=2), Counter(x=1, y=1)), set(), set())
    RenameCounts(counts=[1, 1], losses={'a': 2})
    >>> rename_counts([{"id": "a", "renamed_to": ["x"]}], (Counter(a=2), Counter(x=1)), set(), {"a"})
    RenameCounts(counts=[1], losses={'a': 2})
    """
    before, after = sides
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
    shared = {old for old, indexes in by_old.items() if len(indexes) > 1 or old in cut}
    for index, old in enumerate(olds):
        if old in shared:  # the gain of its final new IDs; a new ID that is renamed away again gains nothing here
            found[index] = max(min((after[new] - before[new] if new not in by_old else 0) for new in news[index]), 0)

    def count(index: int) -> int:
        if index not in found:
            old = olds[index]
            if cycle[index]:
                found[index] = before[old]
            else:  # not on a cycle, so no row that gives into ``old`` comes back to this row
                inflow = sum(count(giver) for giver in into.get(old, [])) + (1 if old in merged else 0)
                found[index] = max(before[old] - after[old] + inflow, 0)
        return found[index]

    counts = [count(index) for index in range(len(renames))]
    losses = {old: max(before[old] - after[old] + sum(count(giver) for giver in into.get(old, []))
                       + (1 if old in merged else 0), 0) for old in shared}
    return RenameCounts(counts, losses)
