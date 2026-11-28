"""The deletion rules of one batch: a batch never deletes production code (rulings 34 and 39).

``jacked.testdiet.reconcile`` calls ``deleted_problems``. A file that the
batch deleted outside the run files must hold a test of the before side or
of the baseline, and no in-source test. The one exception is an
``__init__.py`` or a ``conftest.py`` of a folder that the batch emptied of
its tests and removed (ruling 34).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath

from jacked.testdiet import baseline, ids, loss, pytest_files, tree, treefiles
from jacked.testdiet.idset import Sides, deleted_paths, side_paths
from jacked.testdiet.ledger import run_folder
from jacked.testdiet.ledger_model import Check, Problem, baseline_files, is_run_file
from jacked.testdiet.model import SCRIPT_FILE_RE, one_line

#: The files that a batch can delete with a folder that it emptied of its tests (ruling 34).
EMPTIED_FOLDER_FILES = ("__init__.py", "conftest.py")


def deleted_problems(sides: Sides, check: Check, batch: int,
                     get_baseline: Callable[[], baseline.Baseline | None]) -> list[Problem]:
    """A file that the batch deleted outside the run files must be a test file (ruling 34 has one exception).

    A test file holds a test of the before side or of the baseline, and no
    in-source test (ruling 39): a file whose tests are in-source unit tests
    (``ids.in_source``, ``ids.VITEST_IN_SOURCE`` in its body, or a ``.py``
    file of pytest tests that no ``python_files`` pattern of the project's
    pytest config names, ``pytest_files``, ruling 41) holds production code.
    The baseline is read for each batch that deletes a file: a nextest
    collection names no file, and the baseline does.
    """
    top = Path(check.place.top)
    folder = run_folder(check.place)
    deleted = [path for path in deleted_paths(top, sides.before.tree, sides.after.tree)
               if not is_run_file(path, folder)]
    if not deleted:
        return []
    paths = side_paths(top, sides.before)  # one resolve of the before tree (R2-13)
    known = set(paths.values())
    source = {paths[name] for name in sides.before.source_files if name in paths}
    of_pytest = set(paths.values()) if sides.before.runner == "pytest" else set()
    value = get_baseline()
    if value is not None:
        by_id = baseline_files(top, check.ledger["base_tree"], value)
        known |= set(by_id.values())
        source |= {path for test_id, path in by_id.items() if ids.in_source(value.runner or "", test_id)}
        of_pytest |= set(by_id.values()) if value.runner == "pytest" else set()
    source |= _vitest_in_source(top, sides.before.tree.tree, [path for path in deleted if path in known])
    others = [path for path in deleted if path not in known]
    emptied = _emptied_folder_files(top, sides.after.tree.tree, [path for path in deleted if path in known], others)
    problems = [Problem(None, f"batch {batch} deletes {one_line(path)}, a file whose tests are in-source unit "
                              "tests: it holds production code, so a batch edits it and never deletes it")
                for path in deleted if path in known and path in source]
    problems += _pytest_in_source(check, sides, [path for path in deleted if path in of_pytest and path not in source],
                                  batch)
    return problems + [Problem(None, f"batch {batch} deletes {one_line(path)}, a file that holds no test: a run "
                                     "never deletes production code") for path in others if path not in emptied]


def _pytest_in_source(check: Check, sides: Sides, deleted: Sequence[str], batch: int) -> list[Problem]:
    """Ruling 41: each deleted ``.py`` file of pytest tests that no ``python_files`` pattern names is production code.

    The patterns come from the pytest config of the before tree, from the
    gate folder up (``pytest_files.file_rule``). The amendment: a file is a
    test file only when the config of ``base_tree`` names it too, so a batch
    commit that widens ``python_files`` deletes nothing more. Ruling 48 (a):
    each pytest config on the path from the gate folder down to the file
    must name it too, because pytest takes its config from the folder of
    its arguments, which a record cannot show. A file that is
    not ``.py`` is a test file only when a doctest glob names it (R3-4):
    ``test*.txt``, or a ``--doctest-glob`` of the ``addopts`` of the config.
    """
    files = list(deleted)
    if not files:
        return []
    top, folder, before = Path(check.place.top), sides.before.folder, sides.before.tree.tree
    trees = [(before, "")]
    if check.ledger["base_tree"] != before:
        trees.append((check.ledger["base_tree"], ", in base_tree"))
    problems = []
    for path in files:
        # Ruling 48 (a): each config on the path from the gate folder down to the file, in both trees.
        rules = [(rule, where) for tree_hash, where in trees
                 for rule in pytest_files.path_rules(top, tree_hash, folder, path)]
        problems += in_source_problems(path, rules, batch)
    return problems


def in_source_files(top: Path, tree_hash: str, value: baseline.Baseline, by_id: Mapping[str, str]) -> set[str]:
    """The files of ``by_id`` (a test ID to its path from the top) whose tests are in-source tests: production code.

    The rules of ``deleted_problems``, on the tree ``tree_hash`` and the
    gate folder of the baseline ``value``: a nextest unit test
    (``ids.in_source``), a script file with ``ids.VITEST_IN_SOURCE`` in its
    body, and a pytest file that a ``python_files`` pattern or a doctest
    glob of a config on its path does not name (rulings 39, 41 and 48 (a)).
    ``covdiff`` lists these files as not compared.
    """
    source = {path for test_id, path in by_id.items() if ids.in_source(value.runner or "", test_id)}
    paths = sorted(set(by_id.values()) - source)
    source |= _vitest_in_source(top, tree_hash, paths)
    if value.runner == "pytest":
        folder = value.folder or "."
        source |= {path for path in paths if path not in source
                   and not all(rule.names(path) for rule in pytest_files.path_rules(top, tree_hash, folder, path))}
    return source


def in_source_problems(path: str, rules: Sequence[tuple[pytest_files.FileRule, str]], batch: int) -> list[Problem]:
    """Ruling 41: the line of the deleted pytest file ``path`` when a rule of ``rules`` does not name it. No git.

    ``rules`` holds each rule on the path of the file (``pytest_files.path_rules``)
    with the words of its tree: "" for the before tree, ", in base_tree"
    for the base tree. The first rule that does not name the file gives the
    line; when each rule names it, it is a test file, and there is no line.
    """
    refused = next(((rule, where) for rule, where in rules if not rule.names(path)), None)
    if refused is None:
        return []
    shown = one_line(refused[0].shown(path) + refused[1])
    what = "python_files pattern" if path.endswith(".py") else "doctest glob"
    return [Problem(None, f"batch {batch} deletes {one_line(path)}, a file of pytest tests that no {what} names "
                          f"({shown}): its tests are in-source unit tests, so it holds production code, and a batch "
                          "edits it and never deletes it")]


def _vitest_in_source(top: Path, tree_hash: str, paths: Sequence[str]) -> set[str]:
    """Each script file of ``paths`` whose body in ``tree_hash`` holds ``ids.VITEST_IN_SOURCE``.

    No path goes on a command line (R2-14: Windows limits one to 32,767
    characters): the one listing of the tree (``treefiles.tree_entries``,
    which ``side_paths`` read too, R3-7) gives the blob of each path, and
    ``loss.read_blobs`` reads the bodies with one ``git cat-file --batch``
    on standard input. A git failure raises, so the batch fails closed.
    """
    scripts = {path for path in paths if SCRIPT_FILE_RE.search(path)}
    if not scripts:
        return set()
    entries = treefiles.tree_entries(top, tree_hash)
    blobs = {path: entries[path] for path in scripts if entries.get(path)}
    bodies = loss.read_blobs(top, sorted(set(blobs.values())), {})
    marker = ids.VITEST_IN_SOURCE.encode()
    return {path for path, blob in blobs.items() if marker in bodies[blob].tobytes()}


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
