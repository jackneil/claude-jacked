"""The check of a dead-target cut: the test exercises code that does not exist in the base tree.

The field ``dead_target`` has one of three forms:

- ``skip``: the test is skipped for good.
- a path: a file that is not in the base tree and that a commit of the
  history of the base commit deleted. The stem of the file is a whole word
  in the file of the test.
- ``path::name``: a name that no file of the base tree holds as a whole
  word, outside the files of the tests of the dead-target rows. The name is
  a whole word in the file of the test.

In each form, a test that passed in the baseline or in a recorded run is not
a dead target: code that does not exist cannot make a test pass. The form
``skip`` needs a test that is skipped in the baseline. A skipped test (in
each form) must stay skipped in each recorded run, and it needs the unskip
proof (``jacked.testdiet.baseline`` and ``jacked.testdiet.ledger_proofs``). Each check reads git tree objects, never
the files of the work tree. A common name gives a refusal, which is the
safe direction.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from jacked.testdiet import tree, treefiles, treelookup
from jacked.testdiet.ledger_model import Check, baseline_files, is_hex
from jacked.testdiet.model import git_name, one_line

#: The name of a ``path::name`` form: one word of ASCII letters, digits and underscores.
NAME_RE = re.compile(r"[A-Za-z0-9_]+")


def parse_form(value, top: Path) -> tuple[str, str | None, str | None] | None:
    """Return the form of ``value``: ("skip", None, None), ("path", P, None) or ("name", P, N). None when not valid.

    >>> parse_form("skip", Path(".")), parse_form("src/a.py::f", Path("."))
    (('skip', None, None), ('name', 'src/a.py', 'f'))
    >>> parse_form("../a.py", Path(".")) is None
    True
    """
    if not isinstance(value, str) or not value:
        return None
    if value == "skip":
        return ("skip", None, None)
    path, sep, name = value.partition("::")
    if not path or treelookup.relative_path(path, root=top) != path:
        return None
    if not sep:
        return ("path", path, None)
    return ("name", path, name) if NAME_RE.fullmatch(name) else None


def check_dead_targets(check: Check) -> None:
    """Add a problem for each dead-target cut whose path form is not dead, or not linked to its test.

    A tree is checked for presence (``treefiles.has_tree``) only after a read
    of it fails or gives no answer, so the happy path runs no extra git call.
    A base tree that the clone does not hold gives one line for each row.
    """
    base = check.baseline
    rows = [(label, row) for label, row in check.rows if row.get("kind") == "dead-target"]
    if base is None or not rows or not is_hex(check.ledger.get("base_tree")):
        return
    reader = _Reader(Path(check.place.top), check.ledger["base_tree"], base, dead_target_ids(check.rows))
    try:
        found = [(label, text) for label, row in rows for text in reader.row_problems(check, row)]
    except _MissingTree:
        found = [(label, f"the base tree {treefiles.NOT_IN_CLONE}") for label, _ in rows]
    for label, text in found:
        check.add(label, text)


class _MissingTree(Exception):
    """A read of the base tree failed, and the clone does not hold that tree."""


class _Reader:
    """The git reads of ``check_dead_targets``: each tree is asked for at most one time, and only after a failure."""

    def __init__(self, top: Path, base_tree: str, base, dead_ids: set[str]) -> None:
        self.top, self.base_tree, self.base, self.dead_ids = top, base_tree, base, dead_ids
        self.present: dict[str, bool] = {}
        self.paths: dict[str, str] | None = None

    def has(self, tree_hash: str) -> bool:
        if tree_hash not in self.present:
            self.present[tree_hash] = treefiles.has_tree(self.top, tree_hash)
        return self.present[tree_hash]

    def base_read(self, read):
        """The result of ``read()``, a read of the base tree. A failure on a tree that is not there is ``_MissingTree``."""
        try:
            return read()
        except tree.TreeError:
            if not self.has(self.base_tree):
                raise _MissingTree from None
            raise

    def row_problems(self, check: Check, row: Mapping) -> list[str]:
        form = parse_form(row.get("dead_target"), self.top)
        if form is None or form[0] == "skip":
            return []
        if self.paths is None:
            # Ruling 36: the file of a test is a path from the top, in the base tree (a gate in a folder names it
            # from that folder).
            self.paths = self.base_read(lambda: baseline_files(self.top, self.base_tree, self.base))
        test_file = self.paths.get(row["id"])
        if test_file is None:
            return ["the baseline has no file for the test, so the dead target cannot be linked to it"]
        kind, path, name = form
        if kind == "path":
            problems = self._path_problems(path)
            word, what = PurePosixPath(path).stem, "stem"
        else:
            dead_files = {self.paths.get(test_id) for test_id in self.dead_ids} - {None}
            holders = self.base_read(lambda: _holders(self.top, self.base_tree, name)) - dead_files
            problems = [f"the name {name} is in {len(holders)} file(s) of the base tree, so it is not dead"] \
                if holders else []
            word, what = name, "name"
        entry = check.batches.get(row.get("batch"))
        link_tree = entry["before"] if entry is not None else self.base_tree
        try:
            linked = _whole_word_in(self.top, link_tree, word, test_file)
        except tree.TreeError:
            if link_tree == self.base_tree and not self.has(link_tree):
                raise _MissingTree from None
            if not self.has(link_tree):
                return [f"the before tree of batch {row.get('batch')} {treefiles.NOT_IN_CLONE}"]
            raise
        if not linked:
            problems.append(f"the {what} {one_line(word)} is not a whole word in {one_line(test_file)}, "
                            "so the dead target is not linked to the test")
        return problems

    def _path_problems(self, path: str) -> list[str]:
        """The problems of a path form: the file is in the base tree, or no commit deleted it."""
        problems = []
        top, base_commit = self.top, self.base.commit
        if tree.rev(top, f"{self.base_tree}:{path}") is not None:
            problems.append(f"the dead target {one_line(path)} is in the base tree, so it is not dead")
        elif not self.has(self.base_tree):
            raise _MissingTree  # no object for the path: a tree that is not there gives no answer either
        code, out = tree.git(top, "log", "--diff-filter=D", "--format=%H", "-n", "1", base_commit, "--",
                             f":(literal){path}")
        if code != 0 and not self.has(base_commit):
            problems.append(f"the base commit {treefiles.NOT_IN_CLONE}")
        elif code != 0:
            problems.append(f"git cannot read the history of the base commit (git log exited with {code})")
        elif not out.strip() and treefiles.is_shallow(top):
            # The edge of a shallow clone hides the parent of a commit, so the log shows no deletion: say why.
            problems.append(f"the history of the base commit, where a commit deleted {one_line(path)}, "
                            f"{treefiles.NOT_IN_CLONE}")
        elif not out.strip():
            problems.append(f"the dead target {one_line(path)} was never deleted in the history of the base commit")
        return problems


def _holders(top: Path, tree_hash: str, name: str) -> set[str]:
    """The files of the tree ``tree_hash`` that hold ``name`` as a whole word."""
    code, out = tree.git(top, "grep", "-l", "-z", "-w", "-F", "-e", name, tree_hash, "--")
    if code == 1:
        return set()
    if code != 0:
        raise tree.TreeError(f"git grep exited with {code}")
    prefix = f"{tree_hash}:"
    return {git_name(item)[len(prefix):] for item in out.split(b"\0") if item}


def _whole_word_in(top: Path, tree_hash: str, word: str, path: str) -> bool:
    """True when the file ``path`` of the tree ``tree_hash`` holds ``word`` as a whole word."""
    code, _ = tree.git(top, "grep", "-q", "-w", "-F", "-e", word, tree_hash, "--", f":(literal){path}")
    if code not in (0, 1):
        raise tree.TreeError(f"git grep exited with {code}")
    return code == 0


def dead_target_ids(rows: list[tuple[str, Mapping]]) -> set[str]:
    """The test IDs of the dead-target cut rows: a ``(label, row)`` list, as ``Check.rows`` holds.

    ``check_dead_targets`` leaves the files of these tests out of the name
    check of a ``path::name`` form. ``reconcile`` runs ``check_dead_targets``
    on every valid row, so this set is the same as in ``ledger verify``.
    """
    return {row["id"] for _, row in rows if row.get("kind") == "dead-target" and row.get("mark") in
            ("delete", "consolidate")}
