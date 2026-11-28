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
from jacked.testdiet.model import one_line

#: The files that make a folder a rootdir of pytest with no config: findpaths.py:200 and 319 (pytest 9.0.3).
MARKER_FILES = ("pyproject.toml", "setup.py")


def id_files(test_ids: Iterable[str]) -> set[str]:
    """The file part of each pytest ID that names a relative path inside the root. Any file type counts.

    >>> sorted(id_files(["tests/test_a.py::test_x", "README.md::README.md", "/abs/t.py::x"]))
    ['README.md', 'tests/test_a.py']
    """
    separator = ids.FILE_SEPARATORS["pytest"]
    found = set()
    for test_id in test_ids:
        head = test_id.split(separator, 1)[0]
        if head and treelookup.relative_path(head, root=Path(".")) == head:
            found.add(head)
    return found


def listing_problem(top: Path, tree_hash: str, folder: str, files: Iterable[str]) -> str | None:
    """The one line that refuses a pytest listing with the files ``files`` of a gate in ``folder``, or None.

    ``files`` are the file parts of the IDs (``id_files``). ``folder`` is
    from the top. The tree ``tree_hash`` is the tree of the listing.
    """
    names = sorted(files)
    if not names:
        return None
    entries = treefiles.tree_entries(top, tree_hash)
    base = "" if folder in ("", ".") else f"{folder}/"
    for name in names:
        if f"{base}{name}" not in entries and name not in entries:
            return _unresolved_line((top, tree_hash, entries), folder, name)
    view = (top, tree_hash, entries)
    for home in _candidate_folders(entries, folder):
        # The tree test first: a folder that does not resolve each file costs no git call.
        if not all(f"{home}/{name}" in entries for name in names):
            continue
        marker = _marker(view, home)
        if marker is not None:
            return (f"the pytest IDs are ambiguous: each file resolves from the gate folder {one_line(folder)} "
                    f"(or the top) and from {one_line(home)} (such as {one_line(names[0])}), and pytest can take "
                    f"{one_line(home)} as its rootdir ({one_line(marker)}); collect stores nothing and never "
                    f"guesses an ID across two rootdirs. Run the gate from {one_line(home)}, or give it a selection "
                    f"that names a file outside {one_line(home)}.")
    return None


def _unresolved_line(tree_view: tuple[Path, str, Mapping], folder: str, name: str) -> str:
    """The line of a file of an ID that resolves neither from the gate folder nor from the top."""
    top, tree_hash, entries = tree_view
    suffix = f"/{name}"
    homes = sorted(path[:-len(suffix)] for path in entries if path.endswith(suffix))
    if not homes:
        return (f"the file {one_line(name)} of a pytest ID is not in the tree, from the gate folder "
                f"{one_line(folder)} or from any other folder, so collect stores nothing: ids checks only a test "
                "file that git tracks (a test file in a gitignored folder, for example, is not in the tree).")
    marked = [(home, _marker((top, tree_hash, entries), home)) for home in homes]
    home, marker = next(((home, marker) for home, marker in marked if marker is not None), marked[0])
    others = "" if len(homes) == 1 else f" (or {len(homes) - 1} other folder{'' if len(homes) == 2 else 's'})"
    why = (f"pytest took its rootdir from {one_line(marker)}" if marker is not None
           else "pytest took that folder as its rootdir (the options --rootdir and -c can do this)")
    return (f"the pytest IDs name their files from {one_line(home)}{others}, not from the gate folder "
            f"{one_line(folder)} (such as {one_line(name)}): {why}, so run the gate from {one_line(home)}; collect "
            "stores nothing and never guesses an ID across two rootdirs.")


def _marker(tree_view: tuple[Path, str, Mapping], home: str) -> str | None:
    """The file that lets pytest take ``home`` as its rootdir: its pytest config, else a marker file, else None.

    The pytest config is read (with git) only when the folder holds a file
    with a config name.
    """
    top, tree_hash, entries = tree_view
    if any(f"{home}/{name}" in entries for name in pytest_files.CONFIG_NAMES):
        config = pytest_files.folder_config(top, tree_hash, home)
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
