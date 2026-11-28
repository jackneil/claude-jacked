"""The run facts of a protected rename: the cases that the runs of a batch show for one test ID.

The rename gate (``renamegate``) compares the body of a protected test with
its name removed. The context of the test (a mark of its class or module, a
fixture, a ``conftest.py``, a ``describe`` block, a filter of the runner) is
not parsed. Its effect is what the runs show: the count of the cases of the
old ID in the run of the before tree, and of the new ID in the run of the
after tree, with the state of each case. Any difference needs the approval
of a cut.

A side whose ref is a run (``jacked tests run --kind full``) has its cases
(``IdSet.cases``). A side whose ref is a collection has no test states, so
the facts come from the newest full gate run of exactly its tree, with the
gate command of the ledger (``gate_command_sha``) and a clean tree. That run
must pass (``record.ran_clean``). With no such run, the facts are not known,
and the rename needs the approval (fail closed). A test that a run does not
show (a nextest ``#[ignore]`` test, a test that a filter or a skip of its
scope keeps out) has no case, and no case never equals a case.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from jacked.testdiet import history, record
from jacked.testdiet.idset import IdSet
from jacked.testdiet.model import CaseResult, RunMeta


def run_cases(tests: Iterable[CaseResult]) -> dict[str, Counter[str]]:
    """The count of the cases of each test ID in each state.

    >>> from jacked.testdiet.model import CaseResult
    >>> run_cases([CaseResult(id="a", file=None, seconds=None, state="passed", failure_type=None, attempts=1,
    ...                       count=2)])
    {'a': Counter({'passed': 2})}
    """
    found: dict[str, Counter[str]] = {}
    for case in tests:
        found.setdefault(case.id, Counter())[case.state] += case.count
    return found


def describe(cases: Counter[str]) -> str:
    """The cases as a line names them.

    >>> describe(Counter()), describe(Counter({"passed": 1})), describe(Counter({"skipped": 1, "passed": 2}))
    ('no case', '1 case (1 passed)', '3 cases (2 passed, 1 skipped)')
    """
    total = sum(cases.values())
    if total == 0:
        return "no case"
    states = ", ".join(f"{count} {state}" for state, count in sorted(cases.items()) if count)
    return f"{total} case{'' if total == 1 else 's'} ({states})"


class Facts:
    """The cases of each side of one batch, read one time for each tree.

    ``runs`` is the one read of the store (newest first), and ``gate`` is the
    ``gate_command_sha`` of the ledger.
    """

    def __init__(self, store_path: Path, runs: Sequence[RunMeta], gate: str | None) -> None:
        self.store_path, self.runs, self.gate = Path(store_path), runs, gate
        self._trees: dict[str, dict[str, Counter[str]] | None] = {}

    def of(self, side: IdSet, name: str) -> tuple[Mapping[str, Counter[str]] | None, str]:
        """The cases of each ID of ``side`` (``name`` is "before" or "after"), or None and the reason."""
        if side.cases is not None:
            return side.cases, ""
        tree = side.tree.tree
        if tree not in self._trees:
            self._trees[tree] = self._gate_cases(tree)
        if self._trees[tree] is None:
            return None, (f"the ref of the {name} side is a collection, which shows no test states, and the newest "
                          f"full gate run of its tree {tree[:12]} with the gate command of the ledger is missing or "
                          "did not pass: run the gate on that tree with jacked tests run --kind full, then run ids "
                          "again")
        return self._trees[tree], ""

    def _gate_cases(self, tree: str) -> dict[str, Counter[str]] | None:
        """The cases of the newest full gate run of ``tree``, or None when it is missing or did not pass.

        The newest run decides, as for ``seen``: a newer run that did not pass is never hidden by an older pass.
        """
        for meta in self.runs:
            if (meta.tree is None or meta.tree.tree != tree or not meta.tree.clean or meta.kind != "full"
                    or not self.gate or meta.command_sha != self.gate):
                continue
            if record.ran_clean(meta) is not None:
                return None
            data = history.load_tests(self.store_path, meta.id)
            return None if data is None else run_cases(data.tests)
        return None
