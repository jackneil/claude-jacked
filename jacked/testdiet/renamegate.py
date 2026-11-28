"""The rename gate of a protected test: a rename that changes more than the name needs the approval of a cut.

A row that is not a cut row and that renames a protected test (its test is
protected, and ``renamed_to`` names a new ID) needs the approval of a cut of
that test (ruling 54), unless the new test is the old test apart from its
name. The approval of a cut is the status ``proposed``: the pull request
proposes the change, and the run does not make it. The gate has two parts.

1. The body. ``item_print`` gives the print of one test item with its name
   removed, read from a git tree with the scanners of the loss report
   (``loss_scan``). Its own marks are a part of it:

   - pytest: the AST of the function, with its decorators and its arguments.
   - vitest, jest and Playwright: the call from ``test`` or ``it`` to the end
     of its callback, with ``.skip`` and an ``.each`` table, and with no title.
   - Go: the function from ``func`` to its last brace, with no name.
   - nextest: the function with its attributes, with no name.

   The print is None when the tool cannot read the item: the tree does not
   hold its file, the file does not parse or holds a comment or a string
   that does not close, the file declares no test or more than one test with
   that name, or the ID names a Go subtest. A print that is None needs the
   approval (fail closed).

2. The context, by what the runs show (``renamefacts``): the old ID and the
   new ID must have the same cases, with the same state for each, and the
   old ID must have a case that passed: a skipped, xfailed or failed old
   test ran no body, so its runs show no context. A mark of
   a class or a module, a fixture, a ``describe.skip`` or a runner filter
   shows as a case that is skipped or not run. The limit: an ``xfail`` mark
   of an enclosing class over a test that passes. pytest records the case as
   passed, so the runs show no difference.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from jacked.testdiet import ids, loss_scan, renamefacts, store, treefiles
from jacked.testdiet.idset import IdSet, Sides
from jacked.testdiet.ledger_model import LedgerPlace, Problem, file_of, protected_renames, resolve_files
from jacked.testdiet.model import one_line
from jacked.testdiet.treelookup import GitTreeLookup

#: The runners whose ID starts with the file of the test.
_FILE_IDS = tuple(ids.FILE_SEPARATORS)
_APPROVAL = ("a rename of a protected test that changes more than its name needs the approval of a cut, so give "
             "the row the status proposed and keep the test as it is")


@dataclass
class GateRun:
    """One run of the gate on batch ``batch``: the ledger at ``place`` and the sides of the batch.

    It keeps what the run reads one time: one ``GitTreeLookup`` for each
    tree (a full ``git ls-tree``), and the run facts (``renamefacts``),
    which read the store only when a side is a collection.
    """

    place: LedgerPlace
    ledger: Mapping
    sides: Sides
    batch: int
    lookups: dict[str, GitTreeLookup] = field(default_factory=dict)
    facts: renamefacts.Facts | None = None

    def lookup(self, tree_hash: str) -> GitTreeLookup:
        if tree_hash not in self.lookups:
            self.lookups[tree_hash] = GitTreeLookup(Path(self.place.top), tree_hash)
        return self.lookups[tree_hash]

    def run_facts(self) -> renamefacts.Facts:
        if self.facts is None:
            runs = self.sides.runs if self.sides.runs is not None else store.read_runs(Path(self.place.store))
            self.facts = renamefacts.Facts(Path(self.place.store), runs, self.ledger.get("gate_command_sha"))
        return self.facts


def rename_problems(gate: GateRun, rows: Sequence[tuple[str, Mapping]]) -> list[Problem]:
    """One problem for each new ID of a protected rename row of the batch of ``gate`` that is not the old test.

    ``rows`` are the valid rows (``Check.rows``). A row counts when it is
    applied in the batch, is not a cut row, has ``protected``, and names a
    new ID in ``renamed_to``. The body comes first, then the cases that the
    runs show (``renamefacts``).
    """
    problems: list[Problem] = []
    sides = gate.sides
    for label, row, news in gated_rows(rows, gate.batch):
        old = item_print(gate, sides.before, row["id"])
        for new in news:
            now = item_print(gate, sides.after, new)
            why = gate_reason(old, now, lambda new=new: _case_difference(gate.run_facts(), sides, row["id"], new))
            if why is not None:
                problems.append(Problem(label, f"the row renames the protected test {one_line(row['id'])} to "
                                               f"{one_line(new)}, and {why}: {_APPROVAL}"))
    return problems


def gated_rows(rows: Sequence[tuple[str, Mapping]], batch: int) -> list[tuple[str, Mapping, list[str]]]:
    """The rows that the gate of batch ``batch`` checks, with their new IDs (``protected_renames``). No git.

    A row counts when it is applied in the batch, is not a cut row, has
    ``protected``, and names a new ID. A row of an earlier batch is history.

    >>> row = {"id": "a", "mark": "retain", "protected": "security", "renamed_to": ["b"], "status": "applied"}
    >>> [news for _, _, news in gated_rows([("R1", {**row, "batch": 2}), ("R2", {**row, "batch": 1})], 2)]
    [['b']]
    """
    found = []
    for label, row in rows:
        news = protected_renames(row)
        if row["status"] == "applied" and row.get("batch") == batch and news:
            found.append((label, row, news))
    return found


def gate_reason(old: str | None, now: str | None, cases: Callable[[], str | None]) -> str | None:
    """The reason of the gate line of one new ID from the prints of the two bodies, or None. No git.

    ``old`` and ``now`` are the prints of ``body_print`` (None: the tool
    cannot read the body). The body comes first; ``cases`` gives the reason
    of the cases that the runs show, and it is asked only when the two
    bodies are the same apart from the name.
    """
    if old is None or now is None:
        return "the tool cannot read both bodies, so it cannot show that the body is the same"
    if old != now:
        return "the body of the new test is not the body of the old test apart from its name"
    return cases()


def _case_difference(facts: renamefacts.Facts, sides: Sides, old: str, new: str) -> str | None:
    """None when the runs show the same cases for ``old`` and ``new``, else the reason of the gate line."""
    for side, name in ((sides.before, "before"), (sides.after, "after")):
        _, why = facts.of(side, name)
        if why:
            return why
    return case_reason(facts.of(sides.before, "before")[0].get(old) or Counter(),
                       facts.of(sides.after, "after")[0].get(new) or Counter())


def case_reason(then: Counter, now: Counter) -> str | None:
    """The reason of the gate line from the cases of the old ID (``then``) and of the new ID (``now``), or None.

    The cases come from the runs of the batch (``renamefacts``). No git and no store.
    """
    if then and not then.get("passed"):
        # A skipped, xfailed or failed old test ran no body, so the same states after the batch prove no context.
        return (f"the old test did not pass in the runs of the batch ({renamefacts.describe(then)}), so the runs "
                "cannot show its context")
    if then and then == now:
        return None
    return (f"the runs of the batch show other cases: {renamefacts.describe(then)} for the old test and "
            f"{renamefacts.describe(now)} for the new test")


def item_print(gate: GateRun, side: IdSet, test_id: str) -> str | None:
    """The print of the test item ``test_id`` of ``side`` with its name removed, from the tree of ``side``, or None."""
    top = Path(gate.place.top)
    path = _path_of(gate, side, test_id)
    data = None if path is None else treefiles.blob_at(top, side.tree.tree, path)
    return body_print(side.runner, test_id, path, data)


def body_print(runner: str, test_id: str, path: str | None, data: bytes | None) -> str | None:
    """The print of the test item ``test_id`` in the file ``path`` with the content ``data``, name removed. No git.

    None when the tool cannot read the item: no file, a file that is not
    UTF-8 or that the scanner of ``loss_scan`` is not sure of, or no test
    or more than one test with the name of the ID.
    """
    if path is None or data is None:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    found, reason = loss_scan.scan_file(path, text)
    name = _name_of(runner, test_id)
    hits = [item for item in found if item.name == name]
    if reason is not None or name is None or len(hits) != 1:
        return None
    return hits[0].item


def _path_of(gate: GateRun, side: IdSet, test_id: str) -> str | None:
    """The file of ``test_id`` as a path from the top in the tree of ``side``, or None."""
    runner, tree_hash = side.runner, side.tree.tree
    if runner in _FILE_IDS:
        name = file_of(runner, test_id)
        if name is None:
            return None
        found = resolve_files(Path(gate.place.top), tree_hash, treefiles.file_folder(runner, side.folder), [name])
        return found.get(name)
    lookup = gate.lookup(tree_hash)
    if runner == "go":
        found = {lookup.go_file(package, func) for package, func in _go_parts(test_id)} - {None}
        return found.pop() if len(found) == 1 else None
    if runner == "nextest":
        binary, _, test = test_id.partition(" ")
        return lookup.rust_file(binary, test) if test else None
    return None


def _go_parts(test_id: str) -> list[tuple[str, str]]:
    """Each way to read ``test_id`` as ``<package>.<TestName>``. A subtest (``TestA/case``) gives none.

    >>> _go_parts("example.com/m/calc.TestAdds"), _go_parts("example.com/m.TestA/case")
    ([('example.com/m/calc', 'TestAdds')], [])
    """
    parts = []
    start = test_id.find(".Test")
    while start > 0:
        func = test_id[start + 1:]
        if "/" not in func and func.isidentifier():
            parts.append((test_id[:start], func))
        start = test_id.find(".Test", start + 1)
    return parts


def _name_of(runner: str, test_id: str) -> str | None:
    """The name of the declaration of ``test_id`` in its file, as ``loss_scan`` names it, or None.

    >>> _name_of("pytest", "tests/test_a.py::TestX::test_y[a::b]"), _name_of("vitest", "src/a.test.js > g > b")
    ('TestX::test_y', 'b')
    """
    if runner == "pytest":
        tail = test_id.split(ids.FILE_SEPARATORS["pytest"], 1)[1] if "::" in test_id else ""
        return tail.split("[", 1)[0] or None
    if runner in _FILE_IDS:
        return test_id.rsplit(ids.FILE_SEPARATORS[runner], 1)[-1] or None
    if runner == "go":
        parts = _go_parts(test_id)
        return parts[0][1] if len(parts) == 1 else None
    if runner == "nextest":
        test = test_id.partition(" ")[2]
        return test.rsplit("::", 1)[-1] or None
    return None
