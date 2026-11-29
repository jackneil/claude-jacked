"""One normalized test ID for each runner. ``jacked.testdiet.listing`` reads the IDs of a test listing.

The ID of each runner has the form that its own listing prints, so the IDs
of a report and the IDs of a listing can be compared:

========== ================================================ =====================
Runner     ID                                               Listing
========== ================================================ =====================
pytest     ``tests/test_a.py::Class::test_b[1]``            ``pytest --collect-only -q``
vitest     ``src/a.test.js > group > test``                 ``vitest list --no-staticParse``
jest       ``src/a.test.js > group > test``                 ``jest --listTests`` (files only)
playwright ``tests/a.spec.js › group › test``               ``playwright test --list``
go         ``example.com/mod/pkg.TestA/sub``                ``go test -list . ./...`` (top level only)
nextest    ``crate tests::test_a`` (binary ID, test name)   ``cargo nextest list --message-format json``
========== ================================================ =====================

The jest ID needs these jest-junit settings: ``addFileAttribute`` true,
``classNameTemplate`` ``{classname}``, ``titleTemplate`` ``{title}`` and
``ancestorSeparator`` `` > ``. The Playwright ID has no line and no column, so
a test that moves in its file keeps its ID.

A JUnit file of pytest, Go and nextest holds no file path. For these runners
the file comes from a lookup in the tree. A lookup that the tree does not
prove gives ``None``. The ``file`` of a case is always a relative POSIX path
inside the root.

A pytest gate whose rootdir is a folder below the top names its files from
that folder (classname ``tests.test_a``). With a ``treefiles.TreeView`` of
the recorded tree, the lookup (``treelookup.TreeLookup``) finds ``tests/test_a.py`` in that tree, the
path of the gate folder first (ruling 36). The ID and the file keep the path
as pytest names it, so the ID is the ID of the listing
(``tests/test_a.py::test_b``), and the consumers map the file to the top with
``ledger_model.resolve_files``, the same rule.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from jacked.testdiet.model import SCRIPT_FILE_RE
from jacked.testdiet.treelookup import TreeLookup, relative_path

#: The runners whose listing omits each skipped test (``vitest list``, also with ``--no-staticParse``).
#: A collection of such a runner cannot show the removal of a skipped test, so it has run refs only (ruling 37).
LISTING_OMITS_SKIPPED = ("vitest",)
#: The runners whose JUnit report omits each ``#[ignore]`` test of a default run (nextest). A run of such a
#: runner cannot show the removal of an ignored test, so it has collection refs only (ruling 42).
RUN_OMITS_IGNORED = ("nextest",)
#: The separator after the file in the ID of each runner whose ID starts with its file: ``normalize``
#: writes it, and ``ledger_model.file_of`` reads it (quality F12: one source).
FILE_SEPARATORS = {"pytest": "::", "vitest": " > ", "jest": " > ", "playwright": " \u203a "}
#: The text that marks a vitest in-source test (``if (import.meta.vitest)``) in a file of production code.
VITEST_IN_SOURCE = "import.meta.vitest"


def in_source(runner: str, test_id: str) -> bool:
    """True when the test ``test_id`` is an in-source test: its file holds production code (ruling 39).

    nextest: a unit test of a lib, bin, example or bench target. Its binary
    ID (the part before the first space) has no ``::``, or a target with a
    ``/`` (``crate::bin/name``). Only an integration-test binary
    (``crate::name``) is in a test file; the captured report has ``sample``
    and ``sample::integration``. A pytest test is in-source when no
    ``python_files`` pattern of the project's pytest config names its file
    (ruling 41). That needs the config of the tree, so ``deletions`` decides
    it with ``pytest_files``, and this function gives False for pytest. A
    vitest in-source test has no form of its own; ``deletions`` reads
    ``VITEST_IN_SOURCE`` in the file.

    >>> in_source("nextest", "sample tests::passes"), in_source("nextest", "sample::integration t")
    (True, False)
    >>> in_source("pytest", "src/calc.py::calc.add")
    False
    """
    if runner == "nextest":
        _, _, target = test_id.split(" ", 1)[0].partition("::")
        return not target or "/" in target
    return False


def _normalize(runner: str, classname: str, name: str, file: str | None, root: Path,
               report_root: str | None, lookup: TreeLookup) -> tuple[str, str | None]:
    if runner == "pytest":
        found = None
        rel = relative_path(file, root=root, report_root=report_root) if file else None
        if rel and rel.endswith(".py"):
            module = rel[:-3].replace("/", ".")
            if classname == module or classname.startswith(module + "."):
                found = (rel, classname[len(module) + 1:].split(".") if classname != module else [])
        if rel and not rel.endswith(".py") and PurePosixPath(rel).name == name:
            return FILE_SEPARATORS["pytest"].join([rel, name]), rel  # a doctest text file (R4-6)
        text = lookup.pytest_text_file(classname, name) if found is None and file is None else None
        if text is not None:
            return FILE_SEPARATORS["pytest"].join([text, name]), text
        if found is None and file is None:
            found = lookup.pytest_module(classname) if classname else lookup.pytest_module(name)
        if found is None:
            return (FILE_SEPARATORS["pytest"].join([classname, name]) if classname else name), None
        path, rest = found
        if not classname:
            return FILE_SEPARATORS["pytest"].join([path, *rest]), path
        return FILE_SEPARATORS["pytest"].join([path, *rest, name]), path
    if runner in ("vitest", "playwright"):
        rel = relative_path(classname, root=root, report_root=report_root) if classname else None
        separator = FILE_SEPARATORS[runner]
        head = rel or classname
        return (f"{head}{separator}{name}" if head else name), rel
    if runner == "jest":
        rel = relative_path(file, root=root, report_root=report_root) if file else None
        return FILE_SEPARATORS["jest"].join(p for p in (rel or file, classname, name) if p), rel
    if runner == "go":
        return f"{classname}.{name}", lookup.go_file(classname, name.split("/", 1)[0])
    if runner == "nextest":
        return f"{classname} {name}", lookup.rust_file(classname, name)
    rel = relative_path(file, root=root, report_root=report_root) if file else None
    return (FILE_SEPARATORS["pytest"].join([classname, name]) if classname else name), rel


def normalize(runner: str, classname: str, name: str, file: str | None, *, root: Path,
              report_root: str | None = None, lookup: TreeLookup | None = None) -> tuple[str, str | None]:
    """Return the normalized ID and the file of one test case.

    ``classname``, ``name`` and ``file`` are the attributes of the
    ``testcase`` element (``file`` is None when it has none). ``lookup``
    reads the tree at ``root``; give one ``TreeLookup`` for all the cases
    of one report, so each file and folder is read one time.

    >>> normalize("vitest", "src/a.test.js", "group > b", None, root=Path("/x"))
    ('src/a.test.js > group > b', 'src/a.test.js')
    """
    return _normalize(runner, classname, name, file, root, report_root, lookup or TreeLookup(root))


def detect_runner(suite_attributes: Mapping[str, str], first_case: Mapping[str, str]) -> str:
    """Return the runner that wrote a report, or ``"unknown"``.

    ``suite_attributes`` holds the attributes of the root element, plus the
    properties of the first suite (a ``property`` named ``go.version`` is
    the key ``go.version``). ``first_case`` holds the attributes of the
    first ``testcase``.

    >>> detect_runner({"name": "vitest tests"}, {})
    'vitest'
    """
    name = suite_attributes.get("name", "")
    by_name = {"pytest tests": "pytest", "pytest": "pytest", "vitest tests": "vitest",
               "jest tests": "jest", "nextest-run": "nextest"}
    if name in by_name:
        return by_name[name]
    if "go.version" in suite_attributes:
        return "go"
    if "id" in suite_attributes and SCRIPT_FILE_RE.search(first_case.get("classname", "")):
        return "playwright"
    return "unknown"
