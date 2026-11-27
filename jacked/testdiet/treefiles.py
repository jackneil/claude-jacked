"""The files of a git tree, and the one rule that finds a file that a runner names from the folder of its gate.

A runner names a file from its own root, and that root is often the folder of
the gate, not the top of the work tree. Ruling 36: a file ``f`` of a gate in
the folder ``F`` is ``F/f`` when the tree holds that path, else ``f`` when the
tree holds it. ``tree_path`` is that rule. The ledger resolver
(``ledger_model.resolve_files``) and the pytest lookup of the JUnit reader
(``ids.TreeLookup`` with a ``TreeView``) call it, so the lookup proves a
file with the same rule that maps it to the top later. Each read of a tree
is a read of git tree objects, never of the work tree.
"""

from __future__ import annotations

import logging
from collections.abc import Container, Mapping
from pathlib import Path

from jacked.testdiet import tree
from jacked.testdiet.model import emit, error_text, git_name, one_line

logger = logging.getLogger(__name__)


def tree_paths(top: Path, tree_hash: str, env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Return the path of each file of the tree ``tree_hash``, from the top of the work tree.

    ``env`` lets git read objects that are not in the repository (the
    objects of a tree with changes, ``tree.object_env``). A git failure,
    a missing tree object too, raises ``TreeError``.
    """
    code, out = tree.git(Path(top), "ls-tree", "-r", "-z", "--name-only", "--end-of-options", tree_hash, env=env)
    if code != 0:
        raise tree.TreeError(f"git ls-tree exited with {code}; a tree object can be missing")
    return frozenset(git_name(item) for item in out.split(b"\0") if item)


def tree_path(paths: Container[str], folder: str | None, name: str) -> str | None:
    """The path from the top of the file ``name`` of a gate in ``folder``, in a tree that holds ``paths``.

    The path of the gate folder comes first, then the name as the runner
    prints it. None when the tree holds neither.

    >>> tree_path({"sub/tests/a.py", "tests/a.py"}, "sub", "tests/a.py")
    'sub/tests/a.py'
    >>> tree_path({"tests/a.py"}, "sub", "tests/a.py"), tree_path(set(), ".", "a.py") is None
    ('tests/a.py', True)
    """
    if folder not in (None, "", "."):
        joined = f"{folder}/{name}"
        if joined in paths:
            return joined
    return name if name in paths else None


class TreeView:
    """The recorded tree of a run and the folder of its gate, for the pytest lookup of the JUnit reader.

    The paths of the tree are read one time, on the first use. When git
    cannot list them, one line says so, and the view holds no path: each
    lookup then gives no file, as for a tree that does not hold it.
    """

    def __init__(self, top: Path, tree_hash: str, folder: str, objects: Path | None = None) -> None:
        self.top, self.tree_hash, self.folder, self.objects = Path(top), tree_hash, folder, objects
        self._paths: frozenset[str] | None = None

    @property
    def paths(self) -> frozenset[str]:
        if self._paths is None:
            try:
                env = tree.object_env(self.top, self.objects) if self.objects is not None else None
                self._paths = tree_paths(self.top, self.tree_hash, env)
            except tree.TreeError as exc:
                logger.debug("TreeView: the tree cannot be listed", exc_info=True)
                emit(f"the recorded tree cannot be listed ({error_text(exc)}), so a pytest test of the folder "
                     f"{one_line(self.folder)} keeps its class name in its ID.")
                self._paths = frozenset()
        return self._paths

    def find(self, name: str) -> str | None:
        """``tree_path`` of ``name`` in this tree and this folder."""
        return tree_path(self.paths, self.folder, name)
