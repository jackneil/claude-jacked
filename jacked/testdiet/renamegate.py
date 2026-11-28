"""The rename gate of a protected test: a rename with another body needs the approval of a cut (ruling 54).

A row that is not a cut row and that renames a protected test (its test is
protected, and ``renamed_to`` names a new ID) needs the approval of a cut of
that test, unless the body of the new test is the body of the old test
apart from its name. The approval of a cut is the status ``proposed``: the
pull request proposes the change, and the run does not make it.

``item_print`` gives the print of one test item with its name removed, read
from a git tree with the scanners of the loss report (``loss_scan``):

- pytest: the AST of the function, with its decorators and its arguments,
  and its context: the whole file apart from its test functions (imports,
  ``pytestmark``, constants, helpers, fixtures, the decorators and bases of
  each class), and the branch of each ``if`` that holds the test.
- vitest, jest and Playwright: the call from ``test`` or ``it`` to the end of
  its callback, with ``.skip`` and an ``.each`` table, and with no title.
- Go: the function from ``func`` to its last brace, with no name.
- nextest: the function with its attributes, with no name.

The print also holds the skip state and the case count that the scanner
reads from the context of the test (a skip mark of its class, a module
``pytestmark``, the cases of a class parametrize). So the same function in a
skipped or otherwise marked class is not the same test. A rename of the
class alone keeps the context, and so does a change of another test
function. The limit: the fixtures of a ``conftest.py`` or of a plugin (other
files), and an enclosing ``describe`` of a script test, are not a part of
the print.

The print is None when the tool cannot read the item: the tree does not hold
its file, the file does not parse or holds a comment or a string that does
not close, the file declares no test or more than one test with that name,
or the ID names a Go subtest. A row with a print that is None needs the
approval (fail closed).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from jacked.testdiet import ids, loss_scan, treefiles
from jacked.testdiet.idset import IdSet, Sides
from jacked.testdiet.ledger_model import Problem, file_of, protected_renames, resolve_files
from jacked.testdiet.model import one_line
from jacked.testdiet.treelookup import GitTreeLookup

#: The runners whose ID starts with the file of the test.
_FILE_IDS = tuple(ids.FILE_SEPARATORS)
_APPROVAL = ("a rename of a protected test with another body needs the approval of a cut, so give the row the "
             "status proposed and keep the test as it is")


def rename_problems(top: Path, sides: Sides, rows: Sequence[tuple[str, Mapping]], batch: int) -> list[Problem]:
    """One problem for each new ID of a protected rename row of batch ``batch`` whose body is not the old body.

    ``rows`` are the valid rows (``Check.rows``). A row counts when it is
    applied in batch ``batch``, is not a cut row, has ``protected``, and
    names a new ID in ``renamed_to``.
    """
    problems: list[Problem] = []
    for label, row in rows:
        news = protected_renames(row)
        if row["status"] != "applied" or row.get("batch") != batch or not news:
            continue
        old = item_print(top, sides.before, row["id"])
        for new in news:
            now = item_print(top, sides.after, new)
            pair = f"the row renames the protected test {one_line(row['id'])} to {one_line(new)}"
            if old is None or now is None:
                problems.append(Problem(label, f"{pair}, and the tool cannot read both bodies, so it cannot show "
                                               f"that the body is the same: {_APPROVAL}"))
            elif old != now:
                problems.append(Problem(label, f"{pair}, and the body of the new test is not the body of the old "
                                               f"test apart from its name: {_APPROVAL}"))
    return problems


def item_print(top: Path, side: IdSet, test_id: str) -> str | None:
    """The print of the test item ``test_id`` of ``side`` with its name removed, from the tree of ``side``, or None."""
    path = _path_of(Path(top), side, test_id)
    data = None if path is None else treefiles.blob_at(Path(top), side.tree.tree, path)
    if data is None:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    found, reason = loss_scan.scan_file(path, text)
    name = _name_of(side.runner, test_id)
    hits = [item for item in found if item.name == name]
    if reason is not None or name is None or len(hits) != 1 or hits[0].item is None or hits[0].skipped is None:
        return None
    found = hits[0]
    # The context of the item counts too: a skip mark of its class or module, and the cases of a class parametrize.
    return f"{found.item}:{found.skipped}:{found.cases}"


def _path_of(top: Path, side: IdSet, test_id: str) -> str | None:
    """The file of ``test_id`` as a path from the top in the tree of ``side``, or None."""
    runner, tree_hash = side.runner, side.tree.tree
    if runner in _FILE_IDS:
        name = file_of(runner, test_id)
        if name is None:
            return None
        return resolve_files(top, tree_hash, treefiles.file_folder(runner, side.folder), [name]).get(name)
    lookup = GitTreeLookup(top, tree_hash)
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
