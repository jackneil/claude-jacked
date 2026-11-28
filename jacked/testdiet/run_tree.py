"""The tree and the input files of a gate run: the identity before and after, and the ``--input`` fingerprint.

A move from ``run`` (round 3 of the Task 2 fixes: Task 2 took ``run`` past
400 lines). The names lost their leading underscore, because ``run``
calls them from another module; no code changed.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from jacked.testdiet import globs, tree
from jacked.testdiet.history import INPUTS_UNAVAILABLE
from jacked.testdiet.model import TreeId, emit


def inputs_changed(top: Path, inputs: Sequence[str], before: str | None) -> bool | None:
    """True when the gate changed the ``--input`` files, and one line says so. None with no fingerprint."""
    if not inputs or before is None or before == INPUTS_UNAVAILABLE:
        return None
    if globs.inputs_fingerprint(top, inputs) == before:
        return False
    emit("the gate changed the --input files, so this run cannot prove a tree. Make the gate write "
         "them outside the --input globs.")
    return True


def read_tree(cwd: Path, objects: Path | None, *, quiet: bool = False) -> TreeId | None:
    """The tree identity. When there is none, one line says why, unless ``quiet``."""
    found, problem = tree.tree_state(cwd, objects=objects)
    if found is None and not quiet:
        emit(tree.no_tree_line(problem))
    return found


def hash_inputs(top: Path, inputs: Sequence[str]) -> str | None:
    """The ``--input`` fingerprint. Each glob that matches no regular file gives one line."""
    sha, empty = globs.input_fingerprint(top, inputs)
    for pattern in empty:
        emit(f"no regular file matches the --input pattern {pattern!r}. "
             "It is in the fingerprint as a pattern with no file.")
    return sha


def top_or_none(cwd: Path) -> Path | None:
    """The top of the work tree, or None. With None, one line names the git failure."""
    try:
        return tree.work_tree_top(cwd)
    except tree.TreeError as exc:
        emit(f"{exc}. The gate runs, and the run is not recorded.")
        return None


def tree_changed(before: TreeId | None, after: TreeId | None) -> bool | None:
    """False only when both identities exist and are equal. None when one of them is missing."""
    if before is None or after is None:
        return None
    return before != after


def print_changes(cwd: Path, before: TreeId, after: TreeId, objects: Path | None) -> None:
    if before.tree == after.tree:
        emit("the gate changed the HEAD commit. The content of the tree is the same. "
             "This run cannot prove a tree. Make the gate keep HEAD as it is.")
        return
    try:
        paths = tree.changed_paths(cwd, before, after, objects=objects)
    except tree.TreeError:
        emit("the gate changed the work tree. The changed paths are not available. "
             "This run cannot prove a tree. Run git status to see the changed paths.")
        return
    count = "1 path" if len(paths) == 1 else f"{len(paths)} paths"
    emit(f"the gate changed {count} in the work tree. This run cannot prove a tree:")
    for path in paths:
        emit(f"  {path}")
    emit("add these paths to .gitignore, or make the gate write them outside the work tree.")
