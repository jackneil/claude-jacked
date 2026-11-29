"""The lookups in the tree for runners whose JUnit report holds no file path (pytest, Go and nextest).

``ids.normalize`` calls them. A lookup that the tree does not prove gives
``None``, and the file of a case is always a relative POSIX path inside the
root (``relative_path``). This module was a part of ``ids`` (a pure move in
round 3 of the Task 2 fixes, when ``ids`` passed 400 lines).
"""

from __future__ import annotations

import logging
import os
import re
import tomllib
from pathlib import Path

from jacked.regular_file import open_regular_fd
from jacked.testdiet import tree
from jacked.testdiet.model import emit, one_line
from jacked.testdiet.treefiles import TreeView, blob_at, dotted_paths, tree_paths

logger = logging.getLogger(__name__)

_SKIP_DIRS = {".git", "node_modules", "target", "vendor", "__pycache__"}
_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:/")


def _read_tree_file(path: Path) -> bytes | None:
    """Return the bytes of a regular file of the tree, or None."""
    try:
        fd = open_regular_fd(path)
    except OSError:
        return None
    try:
        parts = []
        while chunk := os.read(fd, 1 << 16):
            parts.append(chunk)
        return b"".join(parts)
    finally:
        os.close(fd)


def _is_file_in_root(root: Path, rel: str, *, folder: bool = False) -> bool:
    if os.name == "nt" and any(part.endswith((".", " ")) for part in rel.split("/")):
        # Windows drops a dot or a space at the end of a name, so "tests./a.py"
        # opens "tests/a.py". The tree cannot hold such a name there.
        return False
    path = root / rel
    if not (path.is_dir() if folder else path.is_file()):
        return False
    real_root = os.path.realpath(root)
    return os.path.realpath(path).startswith(real_root.rstrip(os.sep) + os.sep)


def relative_path(text: str, *, root: Path, report_root: str | None = None) -> str | None:
    """Return ``text`` as a relative POSIX path inside the root, or None.

    An absolute path that starts with ``report_root`` (or with the root
    itself) becomes relative to it. The match is on text with ``/``
    separators. A path that is absolute in a different way, or that holds
    ``..``, ``.``, an empty part or a part with ``:`` (a Windows drive),
    gives None.

    >>> relative_path("/work/src/a.js", root=Path("/x"), report_root="/work")
    'src/a.js'
    >>> relative_path("../a.js", root=Path("/x")) is None
    True
    """
    value = text.replace("\\", "/")
    if value.startswith("/") or _WINDOWS_ABSOLUTE.match(value):
        prefixes = [report_root] if report_root else []
        prefixes += [root.as_posix(), Path(os.path.realpath(root)).as_posix()]
        for prefix in prefixes:
            prefix = prefix.replace("\\", "/").rstrip("/")
            if prefix and value.startswith(prefix + "/"):
                value = value[len(prefix) + 1:]
                break
        else:
            return None
    if value.startswith("./"):
        value = value[2:]
    parts = value.split("/")
    # A part with ":" can be a Windows drive ("C:a.js" is relative to the
    # current folder of drive C, not to the root) or an alternate data stream.
    if not value or any(part in ("", ".", "..") or ":" in part for part in parts):
        return None
    return value


def name_parts(dotted: str) -> list[str] | None:
    """The parts of a dotted pytest class name, or None when the name cannot be a path of the tree.

    pytest names ``.ci/test_a.py`` ``.ci.test_a``: an empty part is the
    leading dot of the next name, so it must come before a part that is not
    empty. An empty name, an empty last part and two empty parts in a row
    give None.

    >>> name_parts(".ci.test_a"), name_parts("tests..hidden.test_b")
    (['', 'ci', 'test_a'], ['tests', '', 'hidden', 'test_b'])
    >>> name_parts(""), name_parts("a."), name_parts("a...b")
    (None, None, None)
    """
    parts = dotted.split(".")
    if not dotted or not parts[-1] or any(not part and not after for part, after in zip(parts, parts[1:])):
        return None
    return parts


class TreeLookup:
    """Lookups in the tree for runners whose report holds no file path.

    One object reads each file, lists each folder and answers each lookup
    one time: the answers are kept for the life of the object, because the
    tree does not change during one read. Make a new one for each read.

    ``view`` is the recorded tree of a run whose gate is in a folder below
    the top (``treefiles.TreeView``). The pytest lookup then proves each
    file in that tree, the path of the gate folder first (ruling 36). With
    no view, it proves the file in the work tree at the top. The file that
    it gives is always the path as pytest names it.
    """

    def __init__(self, root: Path, view: TreeView | None = None):
        self.root = root
        self.view = view
        self._manifests: dict[str, list[str]] = {}
        self._texts: dict[str, bytes | None] = {}
        self._memo: dict[tuple, object] = {}

    def _cached(self, key: tuple, compute):
        if key not in self._memo:
            self._memo[key] = compute()
        return self._memo[key]

    def _in_root(self, rel: str) -> bool:
        return self._cached(("file", rel), lambda: _is_file_in_root(self.root, rel))

    def _listing(self, folder: str) -> list[str] | None:
        def read() -> list[str] | None:
            try:
                return sorted(os.listdir(self.root / folder))
            except OSError:
                return None
        return self._cached(("listdir", folder), read)

    def _text(self, rel: str) -> bytes | None:
        if rel not in self._texts:
            self._texts[rel] = _read_tree_file(self.root / rel) if self._in_root(rel) else None
        return self._texts[rel]

    def manifests(self, name: str) -> list[str]:
        """Return the relative paths of each file called ``name`` in the tree."""
        if name not in self._manifests:
            found = []
            for folder, dirs, files in os.walk(self.root):
                dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
                if name in files:
                    rel = Path(os.path.relpath(Path(folder) / name, self.root)).as_posix()
                    found.append(rel)
            self._manifests[name] = found
        return self._manifests[name]

    def pytest_module(self, dotted: str) -> tuple[str, list[str]] | None:
        """Find the longest dotted prefix that is a ``.py`` file. Return it, as pytest names it, and the rest."""
        return self._cached(("pytest", dotted), lambda: self._pytest_module(dotted))

    def _pytest_module(self, dotted: str) -> tuple[str, list[str]] | None:
        """The longest dotted prefix that is a file; a dot can be a folder separator or a dot in a folder name (R2-19).

        Two files with one dotted name (``a/b.c/t.py`` and ``a/b/c/t.py``)
        are not a guess: the ID keeps its class name, and one line says why.
        """
        parts = name_parts(dotted)
        if parts is None:
            return None
        found = dotted_paths(parts, lambda rel: bool(relative_path(rel, root=self.root)) and self._holds(rel),
                             self._holds_folder)
        if not found:
            return None
        end = max(count for _, count in found)
        paths = sorted({rel for rel, count in found if count == end})
        if len(paths) > 1:
            emit(f"the pytest class name {one_line(dotted)} is the dotted name of {len(paths)} files, such as "
                 f"{one_line(paths[0])} and {one_line(paths[1])}, so its tests keep the class name in their IDs.")
            return None
        return paths[0], parts[end:]

    def pytest_text_file(self, classname: str, name: str) -> str | None:
        """The doctest text file of a JUnit case of pytest (R4-6), as pytest names it, or None.

        pytest names the item of a doctest text file with the file name, so
        ``docs/test_a.txt`` gives the class name ``docs.test_a.txt`` and the
        name ``test_a.txt``. A Python test name has no dot outside its
        parameters, so a name with no dot, or with ``[``, is no file name. The
        folder part is a dotted name, as in ``pytest_module``; the tree must
        hold the file. Two files with one dotted name are not a guess.

        >>> class View:  # a tree with docs.v2/test_a.txt and README.md
        ...     def find(self, rel): return rel if rel in ("docs.v2/test_a.txt", "README.md") else None
        ...     def holds_folder(self, rel): return rel == "docs.v2"
        >>> lookup = TreeLookup(Path("."), View())
        >>> lookup.pytest_text_file("docs.v2.test_a.txt", "test_a.txt"), lookup.pytest_text_file("README.md", "README.md")
        ('docs.v2/test_a.txt', 'README.md')
        >>> lookup.pytest_text_file("tests.test_a", "test_a"), lookup.pytest_text_file("x.test_b.txt", "test_b.txt")
        (None, None)
        """
        return self._cached(("text", classname, name), lambda: self._pytest_text_file(classname, name))

    def _pytest_text_file(self, classname: str, name: str) -> str | None:
        if "." not in name or "[" in name or "/" in name or name.endswith(".py"):
            return None
        if classname == name:
            return name if relative_path(name, root=self.root) and self._holds(name) else None
        if not classname.endswith("." + name):
            return None
        parts = name_parts(classname[:-len(name) - 1])
        if parts is None:
            return None
        found = dotted_paths(parts, lambda rel: bool(relative_path(rel, root=self.root)) and self._holds(rel),
                             self._holds_folder, "/" + name)
        paths = sorted({rel for rel, count in found if count == len(parts)})
        if len(paths) > 1:
            emit(f"the pytest class name {one_line(classname)} is the dotted name of {len(paths)} files, such as "
                 f"{one_line(paths[0])} and {one_line(paths[1])}, so its tests keep the class name in their IDs.")
            return None
        return paths[0] if paths else None

    def _holds_folder(self, rel: str) -> bool:
        """True when the tree holds the folder ``rel``: the view when there is one, else the root."""
        if self.view is not None:
            return self.view.holds_folder(rel)
        return self._cached(("folder", rel), lambda: _is_file_in_root(self.root, rel, folder=True))

    def _holds(self, rel: str) -> bool:
        """True when the tree holds the file ``rel`` that pytest names: the view when there is one, else the root."""
        if self.view is not None:
            return self.view.find(rel) is not None
        return self._in_root(rel)

    def go_file(self, package: str, test: str) -> str | None:
        """Find the ``_test.go`` file of ``package`` that declares ``func test(``."""
        return self._cached(("go", package, test), lambda: self._go_file(package, test))

    def _go_file(self, package: str, test: str) -> str | None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", test):
            return None
        declares = re.compile(rb"^func\s+" + re.escape(test.encode()) + rb"\s*\(", re.MULTILINE)
        for mod_file in self.manifests("go.mod"):
            match = re.search(rb"^module\s+\"?([^\s\"]+)", self._text(mod_file) or b"", re.MULTILINE)
            if not match:
                continue
            module = match.group(1).decode("utf-8", errors="replace")
            if package == module:
                sub = ""
            elif package.startswith(module + "/"):
                sub = package[len(module) + 1:]
            else:
                continue
            parent = Path(mod_file).parent.as_posix()
            folder = "/".join(p for p in ("" if parent == "." else parent, sub) if p)
            if folder and relative_path(folder, root=self.root) is None:
                return None
            names = self._listing(folder)
            if names is None:
                return None
            for name in names:
                rel = f"{folder}/{name}" if folder else name
                if name.endswith("_test.go") and declares.search(self._text(rel) or b""):
                    return rel
        return None

    def _crate_dirs(self) -> dict[str, str]:
        return self._cached(("crates",), self._read_crate_dirs)

    def _read_crate_dirs(self) -> dict[str, str]:
        crates: dict[str, str] = {}
        for rel in self.manifests("Cargo.toml"):
            try:
                data = tomllib.loads((self._text(rel) or b"").decode("utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                continue
            name = data.get("package", {}).get("name") if isinstance(data.get("package"), dict) else None
            if isinstance(name, str):
                folder = Path(rel).parent.as_posix()
                crates.setdefault(name, "" if folder == "." else folder)
                crates.setdefault(name.replace("-", "_"), "" if folder == "." else folder)
        return crates

    def rust_file(self, binary_id: str, test: str) -> str | None:
        """Find the file that declares the nextest test ``test`` of ``binary_id``."""
        return self._cached(("rust", binary_id, test), lambda: self._rust_file(binary_id, test))

    def _rust_file(self, binary_id: str, test: str) -> str | None:
        crate, _, kind = binary_id.partition("::")
        crates = self._crate_dirs()
        if crate not in crates:
            return None
        base = crates[crate]

        def join(*parts: str) -> str:
            return "/".join(p for p in (base, *parts) if p)

        if not kind:
            entries = [join("src", "lib.rs")]
        elif kind.startswith("bin/"):
            name = kind[4:]
            entries = [join("src", "bin", f"{name}.rs"), join("src", "bin", name, "main.rs")]
            if name in (crate, crate.replace("_", "-")):
                entries.insert(0, join("src", "main.rs"))
        else:
            folder = {"example": "examples", "bench": "benches"}.get(kind.partition("/")[0], "tests")
            name = kind.partition("/")[2] if "/" in kind else kind
            entries = [join(folder, f"{name}.rs"), join(folder, name, "main.rs")]
        entry = next((e for e in entries if relative_path(e, root=self.root) and self._in_root(e)), None)
        if entry is None:
            return None
        parts = test.split("::")
        modules, leaf = parts[:-1], parts[-1]
        entry_path = Path(entry)
        module_base = entry_path.parent if entry_path.name in ("lib.rs", "main.rs", "mod.rs") else (
            entry_path.parent / entry_path.stem)
        found = entry
        for end in range(len(modules), 0, -1):
            stem = (module_base / "/".join(modules[:end])).as_posix()
            hit = next((c for c in (f"{stem}.rs", f"{stem}/mod.rs")
                        if relative_path(c, root=self.root) and self._in_root(c)), None)
            if hit:
                found = hit
                break
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", leaf):
            return None
        declares = re.compile(rb"\bfn\s+" + re.escape(leaf.encode()) + rb"\b")
        return found if declares.search(self._text(found) or b"") else None


class GitTreeLookup(TreeLookup):
    """The lookups of ``TreeLookup`` in a git tree, not in the work tree: the same rules, read from git objects.

    The rename gate (``renamegate``) finds the file of a Go or nextest test
    in the before tree and in the after tree of a batch with it. The paths
    of the tree are read one time. A tree that git cannot list holds no
    file, so each lookup gives None.
    """

    def __init__(self, top: Path, tree_hash: str) -> None:
        super().__init__(Path(top))
        self.tree_hash = tree_hash
        self._paths: frozenset[str] | None = None

    @property
    def paths(self) -> frozenset[str]:
        if self._paths is None:
            try:
                self._paths = tree_paths(self.root, self.tree_hash)
            except tree.TreeError:
                logger.debug("GitTreeLookup: the tree cannot be listed", exc_info=True)
                self._paths = frozenset()
        return self._paths

    def _in_root(self, rel: str) -> bool:
        return rel in self.paths

    def _holds_folder(self, rel: str) -> bool:
        return any(path.startswith(f"{rel}/") for path in self.paths)

    def _listing(self, folder: str) -> list[str] | None:
        prefix = f"{folder}/" if folder else ""
        names = {path[len(prefix):].split("/", 1)[0] for path in self.paths if path.startswith(prefix)}
        return sorted(names) or None

    def _text(self, rel: str) -> bytes | None:
        if rel not in self._texts:
            self._texts[rel] = blob_at(self.root, self.tree_hash, rel) if rel in self.paths else None
        return self._texts[rel]

    def manifests(self, name: str) -> list[str]:
        """The paths of each file called ``name``, in the order and with the folders that ``TreeLookup`` walks."""
        if name not in self._manifests:
            found = [path for path in self.paths if path.rsplit("/", 1)[-1] == name
                     and not any(part in _SKIP_DIRS or part.startswith(".") for part in path.split("/")[:-1])]
            self._manifests[name] = sorted(found, key=lambda path: path.split("/")[:-1])
        return self._manifests[name]
