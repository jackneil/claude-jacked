"""The summary of the data of one run: its verdict, its counts, its failing set and its test seconds.

``jacked.testdiet.history`` re-exports each name, so a caller reads them from
there too. The functions read only the data of the run; none of them reads
the store.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

from jacked.testdiet.model import FAILING_STATES, STATES, CaseResult, RunData, RunMeta

#: The states of a test that ran and passed (a flaky test passed after a retry).
_RAN_STATES = ("passed", "flaky")


def failing_signature(cases: Iterable[CaseResult]) -> str | None:
    """Return the SHA-256 of the sorted (id, failure_type) pairs of the failed and error tests.

    A flaky test is not in the failing set. The result is None when no test failed.
    """
    pairs = sorted({(c.id, c.failure_type or "") for c in cases if c.state in FAILING_STATES})
    if not pairs:
        return None
    text = json.dumps(pairs, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def per_state_counts(case: CaseResult) -> dict[str, int]:
    """The count of the tests of ``case`` in each state.

    >>> per_state_counts(CaseResult("a", None, None, "failed", None, 2, 2, (("failed", 1), ("passed", 1))))
    {'failed': 1, 'passed': 1}
    >>> per_state_counts(CaseResult("a", None, None, "passed", None, 1))
    {'passed': 1}
    """
    return dict(case.state_counts) if case.state_counts else {case.state: case.count}


def counts_of(data: RunData | None) -> dict[str, int] | None:
    """Return the number of tests in each state, or None for a run with no report.

    A case counts ``case.count`` tests (ruling 38), each in its own state
    (``per_state_counts``), so the counts match the total that the runner
    prints: two vitest tests with one title, one failed and one passed, are
    1 failed and 1 passed (R3-5).

    >>> counts_of(None) is None
    True
    """
    if data is None:
        return None
    found = dict.fromkeys(STATES, 0)
    for case in data.tests:
        for state, count in per_state_counts(case).items():
            found[state] += count
    return found


def failing_tests(data: RunData | None) -> int:
    """The number of failed and error tests: ``case.count`` tests per case, each in its own state (R3-13).

    ``len(failing_of(data))`` is the number of failing IDs, which is less
    when two tests of vitest or jest with one title fail.
    """
    counts = counts_of(data)
    return 0 if counts is None else sum(counts[state] for state in FAILING_STATES)


def failing_of(data: RunData | None) -> tuple[str, ...]:
    """Return the sorted IDs of the failed and the error tests."""
    if data is None:
        return ()
    return tuple(sorted(case.id for case in data.tests if case.state in FAILING_STATES))


def flaky_of(data: RunData | None) -> tuple[str, ...]:
    """Return the sorted IDs of the flaky tests."""
    if data is None:
        return ()
    return tuple(sorted(case.id for case in data.tests if case.state == "flaky"))


def sum_test_seconds(data: RunData | None) -> float | None:
    """Return the sum of the test seconds that the report holds, or None when no test has a time.

    >>> sum_test_seconds(None) is None
    True
    """
    if data is None:
        return None
    known = [case.seconds for case in data.tests if case.seconds is not None]
    return sum(known) if known else None


def failing_set_summary(records: Iterable[RunMeta]) -> dict[str, int | None]:
    """Return the tree and default-branch counts of the records of one failing set.

    ``trees`` is the number of distinct trees, or None when no record holds
    a tree; ``trees_unknown`` counts the records with no tree.
    ``on_default_branch`` is the number of records on the default branch, or
    None when no record holds that value; ``on_default_branch_unknown``
    counts the records with no value. An unknown value is never 0.
    """
    records = list(records)
    trees = {m.tree.tree for m in records if m.tree is not None}
    known_branch = [m.on_default_branch for m in records if m.on_default_branch is not None]
    return {
        "runs": len(records),
        "trees": len(trees) if trees else None,
        "trees_unknown": sum(1 for m in records if m.tree is None),
        "on_default_branch": sum(known_branch) if known_branch else None,
        "on_default_branch_unknown": len(records) - len(known_branch),
    }


def verdict_of(exit_code: int | None, data: RunData | None) -> str:
    """Return the verdict of a run.

    "unknown": no exit code. "failed": an exit code that is not 0.
    "no-data": exit code 0 and no report, or a report in which no test
    ran (no test, or only skipped tests). "conflict": exit code 0 and a
    failed or an error test, or a failure that only a suite counts. "passed": exit code 0, no failed and no error
    test, and at least one test that passed (a flaky test passed too).
    """
    if exit_code is None:
        return "unknown"
    if exit_code != 0:
        return "failed"
    if data is not None and data.suite_failures:
        return "conflict"  # a failure that only a suite counts is still a failure
    if data is None or not data.tests:
        return "no-data"
    if any(case.state in FAILING_STATES for case in data.tests):
        return "conflict"
    if not any(case.state in _RAN_STATES for case in data.tests):
        return "no-data"
    return "passed"
