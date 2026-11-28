"""The deletion rules of one batch: a batch never deletes production code (rulings 34 and 39).

``jacked.testdiet.reconcile`` calls ``deleted_problems``. A file that the
batch deleted outside the run files must hold a test of the before side or
of the baseline, and no in-source test. The one exception is an
``__init__.py`` or a ``conftest.py`` of a folder that the batch emptied of
its tests and removed (ruling 34).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath

from jacked.testdiet import baseline, ids, loss, tree
from jacked.testdiet.idset import Sides, deleted_paths, side_paths
from jacked.testdiet.ledger import run_folder
from jacked.testdiet.ledger_model import Check, Problem, baseline_files, is_run_file
from jacked.testdiet.model import SCRIPT_FILE_RE, git_name, one_line

#: The files that a batch can delete with a folder that it emptied of its tests (ruling 34).
EMPTIED_FOLDER_FILES = ("__init__.py", "conftest.py")


def deleted_problems(sides: Sides, check: Check, batch: int,
                     get_baseline: Callable[[], baseline.Baseline | None]) -> list[Problem]:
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
    paths = side_paths(top, sides.before)  # one resolve of the before tree (R2-13)
    known = set(paths.values())
    source = {paths[name] for name in sides.before.source_files if name in paths}
    value = get_baseline()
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
    """Each script file of ``paths`` whose body in ``tree_hash`` holds ``ids.VITEST_IN_SOURCE``.

    No path goes on a command line (R2-14: Windows limits one to 32,767
    characters): one ``git ls-tree -r -z`` gives the blob of each path, and
    ``loss.read_blobs`` reads the bodies with one ``git cat-file --batch``
    on standard input. A git failure raises, so the batch fails closed.
    """
    scripts = {path for path in paths if SCRIPT_FILE_RE.search(path)}
    if not scripts:
        return set()
    code, out = tree.git(top, "ls-tree", "-r", "-z", "--end-of-options", tree_hash)
    if code != 0:
        raise tree.TreeError(f"git ls-tree exited with {code}; a tree object can be missing")
    blobs: dict[str, str] = {}
    for item in out.split(b"\0"):
        meta, _, name = item.partition(b"\t")
        fields = meta.split()
        path = git_name(name)
        if len(fields) == 3 and fields[1] == b"blob" and path in scripts:
            blobs[path] = fields[2].decode("ascii")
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
