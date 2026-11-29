"""The files of a git tree, and the one rule that finds a file that a runner names from the folder of its gate.

A runner names a file from its own root, and that root is often the folder of
the gate, not the top of the work tree. Ruling 36: a file ``f`` of a gate in
the folder ``F`` is ``F/f`` when the tree holds that path, else ``f`` when the
tree holds it. ``tree_path`` is that rule, for a runner that names its files
from the gate folder; ``FILE_ROOTS`` says which runners do. The ledger resolver
(``ledger_model.resolve_files``) and the pytest lookup of the JUnit reader
(``treelookup.TreeLookup`` with a ``TreeView``) call it, so the lookup proves a
file with the same rule that maps it to the top later. Each read of a tree
is a read of git tree objects, never of the work tree.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Container, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType

from jacked.testdiet import tree
from jacked.testdiet.model import emit, error_text, git_name, one_line

logger = logging.getLogger(__name__)


def blob_at(top: Path, tree_ish: str, path: str) -> bytes | None:
    """The bytes of the file ``path`` (from the top) in ``tree_ish`` (a tree, a commit or HEAD), or None."""
    code, out = tree.git(Path(top), "cat-file", "blob", f"{tree_ish}:{path}")
    return out if code == 0 else None


def tree_entries(top: Path, tree_hash: str) -> Mapping[str, str | None]:
    """Each path of the tree ``tree_hash`` and its blob ID (None for a submodule), from one ``git ls-tree -r``.

    R3-7: a tree hash names its content, so the listing of one tree is read
    one time for a process (the newest few trees are kept), and each reader
    of that tree shares it: the deletion rule resolves the files of the
    before tree and reads its script bodies with one listing. A git failure
    raises ``TreeError`` and is not kept.
    """
    return _entries(str(Path(top)), tree_hash)


@functools.lru_cache(maxsize=8)
def _entries(top: str, tree_hash: str) -> Mapping[str, str | None]:
    code, out = tree.git(Path(top), "ls-tree", "-r", "-z", "--end-of-options", tree_hash)
    if code != 0:
        raise tree.TreeError(f"git ls-tree exited with {code}; a tree object can be missing")
    found: dict[str, str | None] = {}
    for item in out.split(b"\0"):
        if not item:
            continue
        meta, _, name = item.partition(b"\t")
        fields = meta.split()
        found[git_name(name)] = fields[2].decode("ascii") if len(fields) == 3 and fields[1] == b"blob" else None
    return MappingProxyType(found)


def tree_paths(top: Path, tree_hash: str, env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Return the path of each file of the tree ``tree_hash``, from the top of the work tree.

    ``env`` lets git read objects that are not in the repository (the
    objects of a tree with changes, ``tree.object_env``). With no ``env``,
    the paths come from ``tree_entries``. A git failure, a missing tree
    object too, raises ``TreeError``.
    """
    if env is None:
        return frozenset(tree_entries(top, tree_hash))
    code, out = tree.git(Path(top), "ls-tree", "-r", "-z", "--name-only", "--end-of-options", tree_hash, env=env)
    if code != 0:
        raise tree.TreeError(f"git ls-tree exited with {code}; a tree object can be missing")
    return frozenset(git_name(item) for item in out.split(b"\0") if item)


#: The root that each runner names the file of a case from. "folder": the folder of its gate (pytest from
#: its rootdir, vitest and playwright from their root, jest-junit from its rootDir). "top": the top of the work
#: tree, because the recorder finds the file of a go or nextest test with a lookup in the tree at the top
#: (``treelookup.TreeLookup``). The resolver reads a "top" file as it is, never from the gate folder first, so a tree
#: that holds F/F/x and F/x gives the right file. A runner that is not in the table names it from the folder.
FILE_ROOTS = {"pytest": "folder", "vitest": "folder", "jest": "folder", "playwright": "folder",
              "go": "top", "nextest": "top"}


#: The end of a line for an object that ``ledger verify`` needs and this clone does not hold.
NOT_IN_CLONE = ("is not in this clone, which does not hold the commits of the run: fetch the full history of the branch "
                "(git fetch --unshallow, or fetch-depth: 0 in actions/checkout); a rebase or a squash that drops the "
                "batch commits has the same cause")


def has_tree(top: Path, tree_hash: str) -> bool:
    """True when the repository of ``top`` holds the tree (or the commit) ``tree_hash``."""
    return tree.rev(Path(top), f"{tree_hash}^{{tree}}") is not None


def is_shallow(top: Path) -> bool:
    """True when the repository of ``top`` is a shallow clone (``git rev-parse --is-shallow-repository``)."""
    code, out = tree.git(Path(top), "rev-parse", "--is-shallow-repository")
    return code == 0 and out.strip() == b"true"


def file_folder(runner: str | None, folder: str | None) -> str:
    """The folder that the case files of ``runner`` are named from: the gate folder, or "." for a "top" runner.

    >>> file_folder("pytest", "app"), file_folder("go", "app"), file_folder("unknown", "app"), file_folder("go", None)
    ('app', '.', 'app', '.')
    """
    if FILE_ROOTS.get(runner or "", "folder") == "top" or not folder:
        return "."
    return folder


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


def dotted_paths(parts: Sequence[str], holds: Callable[[str], bool],
                 is_folder: Callable[[str], bool], suffix: str = ".py") -> list[tuple[str, int]]:
    """Each ``.py`` file whose dotted name starts ``parts``, with the count of parts that its path takes (R2-19).

    pytest names the class of a test from its path: each ``/`` becomes a
    ``.`` and ``.py`` goes, so ``tests/api.v2/test_x.py`` gives
    ``tests.api.v2.test_x``. A dot of the name is then a folder separator or
    a dot in a folder name. The search tries each one, but goes only into
    a folder that ``is_folder`` finds, so it reads only folders of the tree.
    ``holds`` proves a file. ``suffix`` follows each dotted prefix: ``.py``
    for a module, or ``/`` and a file name for a doctest text file in a
    folder (R4-6).

    >>> files, folders = {"tests/api.v2/test_x.py"}, {"tests", "tests/api.v2"}
    >>> dotted_paths("tests.api.v2.test_x.TestA".split("."), files.__contains__, folders.__contains__)
    [('tests/api.v2/test_x.py', 4)]
    >>> dotted_paths(["docs", "v2"], {"docs.v2/test_a.txt"}.__contains__, folders.__contains__, "/test_a.txt")
    [('docs.v2/test_a.txt', 2)]
    >>> dotted_paths(["", "ci", "test_a"], {".ci/test_a.py"}.__contains__, {".ci"}.__contains__)  # a dot folder
    [('.ci/test_a.py', 3)]
    """
    found: list[tuple[str, int]] = []

    def walk(prefix: str, start: int) -> None:
        for end in range(start + 1, len(parts) + 1):
            name = prefix + ".".join(parts[start:end])
            if holds(name + suffix):
                found.append((name + suffix, end))
            if end < len(parts) and is_folder(name):
                walk(name + "/", end)

    walk("", 0)
    return found


class TreeView:
    """The recorded tree of a run and the folder of its gate, for the pytest lookup of the JUnit reader.

    The paths of the tree are read one time, on the first use. When git
    cannot list them, one line says so, and the view holds no path: each
    lookup then gives no file, as for a tree that does not hold it.
    """

    def __init__(self, top: Path, tree_hash: str, folder: str, objects: Path | None = None) -> None:
        self.top, self.tree_hash, self.folder, self.objects = Path(top), tree_hash, folder, objects
        self._paths: frozenset[str] | None = None
        self._folders: frozenset[str] | None = None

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

    def holds_folder(self, name: str) -> bool:
        """True when the folder ``name`` is in this tree, as ``find`` finds a file: the gate folder first."""
        if self._folders is None:
            self._folders = frozenset(path.rsplit("/", depth)[0] for path in self.paths
                                      for depth in range(1, path.count("/") + 1))
        return tree_path(self._folders, self.folder, name) is not None
