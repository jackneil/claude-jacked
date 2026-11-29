"""The rootdir check of a pytest listing (rulings 36, 48 (b) and 49).

pytest names each file of a test ID from its rootdir. The rootdir is the
folder of the first pytest config on the path up from the arguments, or of
the first ``pyproject.toml`` (one with no pytest table too), or of a
``setup.py``; the options ``--rootdir`` and ``-c`` set it too (pytest 9,
``_pytest.config.findpaths.locate_config`` and ``determine_setup``). A
record holds no command text, so ``jacked tests collect`` reads the IDs
against the tree, and never guesses an ID across two rootdirs:

- The file part of each ID must resolve from the gate folder, or else from
  the top (ruling 36, ``treefiles.tree_path``). A file that resolves from
  neither refuses the listing. The line names the folder where the file
  resolves, and the config file of that folder when it has one, or says
  that the file is not in the tree (a test file in a gitignored folder,
  for example).
- A listing is ambiguous when a marker folder resolves each file of the
  listing too. A marker folder is a folder strictly between the top and
  the gate folder, or below the gate folder, that holds a pytest config, a
  ``pyproject.toml`` or a ``setup.py``: pytest can take it as its rootdir.
  The check is for the whole listing, not for each ID (ruling 49, as the
  lead amended it): when pytest's rootdir is a marker folder, each file of
  the listing resolves from it, so the listing is ambiguous or one of its
  files does not resolve. A listing that also names a file outside the
  marker folder cannot come from that rootdir. The top and the gate folder
  are not marker folders: an ID that resolves from the gate folder with no
  prefix of the gate folder had the gate folder as its rootdir, because a
  rootdir above it puts that prefix in the ID.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath

from jacked.testdiet import ids, pytest_files, treefiles, treelookup
from jacked.testdiet.ledger_model import file_of
from jacked.testdiet.model import one_line

#: The files that make a folder a rootdir of pytest with no config: findpaths.py:200 and 319 (pytest 9.0.3).
MARKER_FILES = ("pyproject.toml", "setup.py")
#: The consequence in the line of collect, and in the line of a run (ruling 51).
COLLECT = "collect stores nothing"
RUN_REF = "jacked tests ids does not accept this run as a ref"
#: The place of the consequence in a line. one_line escapes a NUL, so no value of the tree can hold it.
_WHAT = "\0what\0"


def id_files(test_ids: Iterable[str]) -> set[str]:
    """The file part of each pytest ID. Any file type counts.

    A file part that is not a relative path inside the root (an empty one,
    from ``-c`` or ``--rootdir``, an absolute one, one with ``..``) is kept
    too: ``listing_problem`` refuses it, because it names no file of the
    tree (R4-3).

    >>> sorted(id_files(["tests/test_a.py::test_x", "README.md::README.md", "::test_y"]))
    ['', 'README.md', 'tests/test_a.py']
    """
    separator = ids.FILE_SEPARATORS["pytest"]
    return {test_id.split(separator, 1)[0] for test_id in test_ids}


def _outside(name: str) -> bool:
    """True when a file part is not a relative path inside the root.

    >>> _outside(""), _outside("/abs/t.py"), _outside("../t.py"), _outside("tests/t.py")
    (True, True, True, False)
    """
    return not name or treelookup.relative_path(name, root=Path(".")) != name


def listing_problem(top: Path, tree_hash: str, folder: str, files: Iterable[str]) -> str | None:
    """The one line that refuses a pytest listing with the files ``files`` of a gate in ``folder``, or None.

    ``files`` are the file parts of the IDs (``id_files``). ``folder`` is
    from the top. The tree ``tree_hash`` is the tree of the listing.
    """
    return listing_line(pytest_files.TreeFiles(str(Path(top)), tree_hash), folder, files, str(Path(top)))


def listing_line(tree: Mapping, folder: str, files: Iterable[str], top: str) -> str | None:
    """``listing_problem`` on the files ``tree`` of the tree (each path from the top, and its content). No git.

    ``tree`` can read a file only when it is asked for one
    (``pytest_files.TreeFiles``); ``top`` is the top of the work tree.
    """
    line = _problem(tree, folder, files, top)
    return None if line is None else line.replace(_WHAT, COLLECT)


def run_problem(top: Path, tree_hash: str, folder: str, test_ids: Iterable[str]) -> str | None:
    """Ruling 51: the one line of a pytest run whose JUnit IDs show a rootdir shift or an ambiguous listing, or None.

    A pytest JUnit report names a test by its dotted class name, and
    ``ids.normalize`` turns a class name into a file from the gate folder
    or from the top. When pytest named the class from another rootdir, no
    file is found, and the ID keeps the class name. So the file that pytest
    named is found again here: the longest dotted prefix that is a ``.py``
    file below another folder of the tree. A class name that names no such
    file (a doctest text file, ``--pyargs``) stays as it is. Then the check
    of ``listing_problem`` runs on the files.
    """
    return run_line(pytest_files.TreeFiles(str(Path(top)), tree_hash), folder, test_ids, str(Path(top)))


def run_line(tree: Mapping, folder: str, test_ids: Iterable[str], top: str) -> str | None:
    """``run_problem`` on the files ``tree`` of the tree (each path from the top, and its content). No git."""
    line = _problem(tree, folder, _run_files(tree, test_ids), top)
    return None if line is None else line.replace(_WHAT, RUN_REF)


def _run_files(entries: Mapping, test_ids: Iterable[str]) -> set[str]:
    """The file of each pytest run ID, as pytest named it.

    An ID whose file part (the text before the first ``::``) is empty gives
    the empty name, which the check refuses: JUnit writes an empty class
    name, so a class gives ``.TestGroup``. An ID with no ``::`` (a
    module-level skip gives ``tests/test_mod.py``) resolves as each other ID
    does (R5-1). When it names no file, it has no file part either (a
    function under ``-c`` outside, a plugin item), so it gives the empty
    name too.

    >>> sorted(_run_files({"tests/test_a.py": None, "b/test_c.py": None, "README.md": None},
    ...                   ["test_a::test_x", "test_a.TestG::test_y", "b/test_c.py::test_z", "README.md::README.md"]))
    ['README.md', 'b/test_c.py', 'test_a.py']
    >>> sorted(_run_files({"tests/test_a.py": None}, ["test_a::test_a"]))  # no file test_a: no doctest item (R5-4)
    ['test_a.py']
    >>> sorted(_run_files({}, ["test_one", ".TestGroup::test_two"]))
    ['']
    >>> sorted(_run_files({"tests/test_imp.py": None}, ["tests/test_imp.py", "test_imp"]))
    ['test_imp.py', 'tests/test_imp.py']
    >>> sorted(_run_files({"b/test_x.py": None}, ["test_one"])), sorted(_run_files({}, ["plugin_item"]))
    ([''], [''])
    >>> sorted(_run_files({".ci/test_a.py": None}, [".ci/test_a.py::test_x", ".ci/test_a.py::TestG::test_y"]))
    ['.ci/test_a.py']
    """
    tree: _DottedTree | None = None  # built on the first ID that needs it
    named: dict[str, set[str]] = {}  # R5-9: one resolve of each dotted name (a class has many IDs)
    files: set[str] = set()
    separator = ids.FILE_SEPARATORS["pytest"]

    def holds(rel: str) -> bool:  # the file of a doctest text item, from the gate folder or any other folder
        return rel in entries or any(path.endswith(f"/{rel}") for path in entries)

    for test_id in test_ids:
        head = test_id.split(separator, 1)[0]
        found = file_of("pytest", test_id, holds)
        if found is not None:
            files.add(found)  # a path in the tree, also in a folder whose name starts with a dot (.ci/test_a.py)
        elif _outside(head):
            files.add(head)  # empty (R4-3: -c, --rootdir or a plugin item), absolute, or with "..": refused
        else:
            if head not in named:
                tree = tree or _DottedTree(entries)
                named[head] = tree.named_below(head)
            # R4-3: a class name with no module (.TestGroup) or an ID with no "::" that names no file has no file part.
            files |= named[head] or ({""} if separator not in test_id or head.startswith(".") else set())
    return files


class _DottedTree:
    """The folders of a tree, kept by the first dotted part of each name in them, for ``named_below``."""

    def __init__(self, entries: Mapping) -> None:
        self.entries = entries
        self.folders: set[str] = set()
        self.by_first: dict[str, set[str]] = {}
        for path in entries:
            parts = path.split("/")
            for index, name in enumerate(parts):
                parent = "/".join(parts[:index])
                if index < len(parts) - 1:
                    self.folders.add("/".join(parts[:index + 1]))
                if parent:  # the top is not "below a folder"
                    self.by_first.setdefault(name.split(".", 1)[0], set()).add(parent)

    def named_below(self, dotted: str) -> set[str]:
        """The file (as pytest named it) of the longest dotted prefix of ``dotted`` below another folder, or none.

        It is the R2-19 rule of ``treefiles.dotted_paths``, from each folder
        that holds a name that starts with the first part, so a dot can be a
        folder separator or a dot in a folder name. Two files at the longest
        prefix (in two folders, or ``a/b.c/t.py`` and ``a/b/c/t.py``) give
        each one: the check then refuses the run, and never picks one.

        >>> tree = _DottedTree({"tests/pkg.py": None, "tests/pkg/test_x.py": None, "a.py": None,
        ...                     "t2/api.v2/test_y.py": None, "xpkg/test_x.py": None})
        >>> tree.named_below("pkg.test_x.TestG"), tree.named_below("a"), tree.named_below("api.v2.test_y")
        ({'pkg/test_x.py'}, set(), {'api.v2/test_y.py'})
        """
        parts = dotted.split(".")
        found: list[tuple[str, int]] = []
        for home in sorted(self.by_first.get(parts[0], ())):
            found += treefiles.dotted_paths(parts, lambda rel, home=home: f"{home}/{rel}" in self.entries,
                                            lambda rel, home=home: f"{home}/{rel}" in self.folders)
        if not found:
            return set()
        longest = max(count for _, count in found)
        return {rel for rel, count in found if count == longest}


def _problem(entries: Mapping, folder: str, files: Iterable[str], top: str) -> str | None:
    """The line of ``listing_problem``, with ``_WHAT`` in the place of its consequence."""
    names = sorted(files)
    if not names:
        return None
    outside = next((name for name in names if _outside(name)), None)
    if outside is not None:
        shown = "it is empty" if not outside else f"such as {one_line(outside)}"
        # R5-8: each cause, with no blame. A plugin item of the session has no file either (::plugin_item).
        return (f"a pytest ID has a file part that is not a path in the work tree ({shown}): the cause can be the "
                "option -c or --rootdir (a rootdir that does not hold the file), or a plugin item that has no file; "
                f"{_WHAT} and never guesses an ID across two rootdirs.")
    base = "" if folder in ("", ".") else f"{folder}/"
    for name in names:
        if f"{base}{name}" not in entries and name not in entries:
            return _unresolved_line((entries, top), folder, name)
    view = (entries, top)
    for home in _candidate_folders(entries, folder):
        # The tree test first: a folder that does not resolve each file costs no git call.
        if not all(f"{home}/{name}" in entries for name in names):
            continue
        marker = _marker(view, home)
        if marker is not None:
            return (f"the pytest IDs are ambiguous: each file resolves from the gate folder {one_line(folder)} "
                    f"(or the top) and from {one_line(home)} (such as {one_line(names[0])}), and pytest can take "
                    f"{one_line(home)} as its rootdir ({one_line(marker)}); {_WHAT} and never "
                    f"guesses an ID across two rootdirs. Run the gate from {one_line(home)}, or give it a selection "
                    f"that names a file outside {one_line(home)}.")
    return None


def _unresolved_line(tree_view: tuple[Mapping, str], folder: str, name: str) -> str:
    """The line of a file of an ID that resolves neither from the gate folder nor from the top."""
    entries, _ = tree_view
    suffix = f"/{name}"
    homes = sorted(path[:-len(suffix)] for path in entries if path.endswith(suffix))
    if not homes:
        return (f"the file {one_line(name)} of a pytest ID is not in the tree, from the gate folder "
                f"{one_line(folder)} or from any other folder, so {_WHAT}: ids checks only a test "
                "file that git tracks (a test file in a gitignored folder, for example, is not in the tree).")
    marked = [(home, _marker(tree_view, home)) for home in homes]
    home, marker = next(((home, marker) for home, marker in marked if marker is not None), marked[0])
    others = "" if len(homes) == 1 else f" (or {len(homes) - 1} other folder{'' if len(homes) == 2 else 's'})"
    why = (f"pytest took its rootdir from {one_line(marker)}" if marker is not None
           else "pytest took that folder as its rootdir (the options --rootdir and -c can do this)")
    return (f"the pytest IDs name their files from {one_line(home)}{others}, not from the gate folder "
            f"{one_line(folder)} (such as {one_line(name)}): {why}, so run the gate from {one_line(home)}; {_WHAT} "
            "and never guesses an ID across two rootdirs.")


def _marker(tree_view: tuple[Mapping, str], home: str) -> str | None:
    """The file that lets pytest take ``home`` as its rootdir: its pytest config, else a marker file, else None.

    The pytest config is read (with git) only when the folder holds a file
    with a config name.
    """
    entries, top = tree_view
    if any(f"{home}/{name}" in entries for name in pytest_files.CONFIG_NAMES):
        config = pytest_files.folder_rule(entries, home, top)
        if config is not None:
            return config[0]
    return next((f"{home}/{name}" for name in MARKER_FILES if f"{home}/{name}" in entries), None)


def _candidate_folders(entries: Mapping, folder: str) -> list[str]:
    """Each folder that can be a marker folder of a gate in ``folder``, in path order, with no git call.

    It is strictly between the top and the gate folder, or below the gate
    folder, and holds a file with a config name or a marker name. The top
    and the gate folder are not marker folders: ruling 36 already reads a
    file from the gate folder first, then from the top. A file at the top
    has no folder part, so the top is never a candidate, and a folder below
    the gate folder starts with the gate folder and a slash, so the gate
    folder itself is never one either.

    >>> _candidate_folders({"a/pytest.ini": None, "a/b/c/setup.py": None, "x/setup.py": None, "a/b/t.py": None}, "a/b")
    ['a', 'a/b/c']
    """
    above = {str(parent) for parent in PurePosixPath(folder or ".").parents}
    base = "" if folder in ("", ".") else f"{folder}/"
    names = set(pytest_files.CONFIG_NAMES) | set(MARKER_FILES)
    homes = set()
    for path in entries:
        home, slash, name = path.rpartition("/")
        if slash and name in names:
            homes.add(home)
    return [home for home in sorted(homes) if home in above or home.startswith(base)]
