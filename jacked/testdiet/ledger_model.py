"""The fields, the fixed values and the shared types of the /test-diet ledger.

``jacked.testdiet.ledger`` re-exports each name. The other ledger modules
import them from here, so no module imports ``ledger`` back.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from jacked.regular_file import NotRegularFileError, is_reparse_point
from jacked.testdiet import ids, model, privacy, tree, treefiles, treelookup
from jacked.testdiet.model import TreeId
from jacked.testdiet.record import LOCAL

#: The version of the ledger format that ``ledger verify`` reads.
LEDGER_VERSION = 1
MARKS = ("retain", "fix", "consolidate", "delete", "speed", "tier")
#: The kinds of a cut. Not ``model.KINDS`` (the ``--kind`` of a run).
CUT_KINDS = ("dead-target", "the-past", "shape", "duplicate", "covered", "test")
STATUSES = ("planned", "applied", "proposed")
METHODS = ("defect", "refactor", "unskip")
EVIDENCE = ("detects", "callers", "remaining_proof", "history", "dead_code", "risk", "validate")
SET_VERDICTS = ("checkout-state", "known-failure", "real-guard", "brittle")
AREA_STATES = ("open", "done")
#: The values of a proof result (``subject``, ``keeper``, ``after``, ``rest``), or null.
RESULTS = ("failed", "passed")
#: The marks that remove a test from the tree.
CUTS = ("delete", "consolidate")
#: The marks whose rows need the baseline.
BASELINE_MARKS = ("delete", "consolidate", "speed", "fix")
#: The marks whose proof holds ``commits`` (the subject and the after commit of the chain), not ``commit``.
CHAIN_PROOF_MARKS = ("speed", "fix", "consolidate")

LEDGER_FIELDS = ("version", "scope", "base_tree", "gate_command_sha", "baseline_run", "baseline_sha",
                 "id_command_sha", "coverage", "areas", "failing_sets", "batches", "rows")
#: ``restore_reason`` is the reason of a restore (ruling 4): the old cut row becomes a retain row of the
#: restore batch, and ``jacked tests ids`` accepts its test as an added ID only with this text.
ROW_FIELDS = ("key", "id", "mark", "kind", "area", "batch", "status", *EVIDENCE, "dead_target", "keeper",
              "renamed_to", "protected", "proof", "tier_runner", "tier_cadence", "restore_reason")
PROOF_FIELDS = ("method", "patch", "patch_sha", "row_digest", "commit", "commits", "blobs", "subject",
                "keeper", "after", "rest", "ran_at")
BATCH_FIELDS = ("before", "after", "before_ref", "after_ref")
AREA_FIELDS = ("files", "state")
FAILING_SET_FIELDS = ("signature", "tests", "base", "verdict", "row")
BLOB_FIELDS = ("path", "blob")
COMMITS_FIELDS = ("subject", "after")
#: The coverage block that ``jacked tests covdiff`` writes (ruling 32): its sides, its lost lines, its files not compared.
COVERAGE_FIELDS = ("before", "after", "lost", "not_compared")
COVERAGE_SIDE_FIELDS = ("xml_sha256", "tree")
LOST_FIELDS = ("file", "lines")
NOT_COMPARED_FIELDS = ("file", "reason")
NOT_COMPARED_REASONS = ("changed", "two-files", "not-in-tree", "in-source-test")
BLOB_NAMES = ("subject", "keeper", "after")
#: The fields of a row that ``row_digest`` reads: the claim of the row. ``protected`` is a part of it (ruling 54), so a
#: row that gets protected after its ids is a row that changed, and a new ids applies the rename gate to it.
DIGEST_FIELDS = ("id", "mark", "kind", "keeper", "renamed_to", "dead_target", "protected")

#: The name of the object of each field list, for the line of an unknown field.
_OBJECT_NAMES = {LEDGER_FIELDS: "a ledger", ROW_FIELDS: "a row", PROOF_FIELDS: "a proof", AREA_FIELDS: "an area",
                 FAILING_SET_FIELDS: "a failing set", BLOB_FIELDS: "a blob entry",
                 COMMITS_FIELDS: "the commits of a proof", COVERAGE_FIELDS: "the coverage block",
                 COVERAGE_SIDE_FIELDS: "a side of the coverage block", LOST_FIELDS: "a lost entry of the coverage block",
                 NOT_COMPARED_FIELDS: "a not_compared entry of the coverage block"}

KEY_RE = re.compile(r"R[0-9]{3,}")
#: The folder that holds each run folder of the work tree: ``docs/test-diet/<name>``.
RUN_FOLDER_PARENT = ("docs", "test-diet")
#: The files of a run folder that a link of the chain may change. Each other path counts as outside.
RUN_FILES = ("ledger.json", "report.html", "baseline.json")
PROOF_FILE_RE = re.compile(rf"proofs/{KEY_RE.pattern}\.patch")
BATCH_KEY_RE = re.compile(r"[1-9][0-9]*")
HEX_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

#: The words that a ledger holds by itself. A host whose name is such a word is not a hit.
LEDGER_WORDS = frozenset(word.lower() for word in (
    LOCAL, *model.KINDS, *model.VERDICTS, *model.RUNNERS, *model.STATES, *MARKS, *CUT_KINDS, *STATUSES,
    *METHODS, *SET_VERDICTS, *AREA_STATES, *LEDGER_FIELDS, *ROW_FIELDS, *PROOF_FIELDS, *BATCH_FIELDS,
    *AREA_FIELDS, *FAILING_SET_FIELDS, *BLOB_FIELDS, *COVERAGE_FIELDS, *COVERAGE_SIDE_FIELDS, *LOST_FIELDS,
    *NOT_COMPARED_FIELDS, *NOT_COMPARED_REASONS,
    "skip", "jacked", "tests", "gate", "junit"))


class LedgerError(ValueError):
    """A ledger file cannot be read or written: a link, a file that is not JSON, or not an object."""


class LinkError(LedgerError):
    """A path that the ledger reads or writes has a part that is a link."""


class MissingObject(tree.TreeError):
    """A tree object of the chain is not in the repository. Not a time-out and not a missing git."""


@dataclass(frozen=True)
class Problem:
    """One reason why a ledger is not ready. ``row`` is the key of the row, or None for the ledger."""

    row: str | None
    text: str


@dataclass(frozen=True)
class LedgerPlace:
    """Where a ledger is: the history store, the folder of ``ledger.json``, and the top of the work tree."""

    store: Path
    ledger_dir: Path
    top: Path


@dataclass
class Check:
    """The state of one ``verify_ledger``: what each check reads, and the problems so far.

    ``rows`` holds each row whose fields have the right types, with its
    label. ``batches`` maps each batch number whose entry is valid to its
    entry. ``final_tree`` is the after of the last batch, or ``base_tree``.
    ``baseline`` is the ``Baseline`` when the baseline proves the base tree.
    ``runs`` is the one read of the history store (``store.read_runs``).
    """

    ledger: Mapping
    place: LedgerPlace
    rows: list[tuple[str, dict]] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    folder: str | None = None
    batches: dict[int, dict] = field(default_factory=dict)
    final_tree: str | None = None
    baseline: object | None = None
    runs: list | None = None
    full_privacy: bool = False  # the login too (privacy.check_values): ids, and verify on the recording machine
    private: list[Problem] = field(default_factory=list)  # the privacy problems, also in problems; no rule filters them

    def add(self, row: str | None, text: str) -> None:
        self.problems.append(Problem(row, text))


def row_digest(row: Mapping) -> str:
    """The SHA-256 of the claim of ``row``: its id, mark, kind, keeper, renamed_to, dead_target and protected.

    A missing field is null, and a missing ``renamed_to`` is an empty list.
    A proof holds this digest, so an edit of the claim makes the proof stale.

    >>> row_digest({"id": "t", "mark": "delete"}) == row_digest({"id": "t", "mark": "delete", "renamed_to": []})
    True
    """
    claim = {name: row.get(name) for name in DIGEST_FIELDS}
    if claim["renamed_to"] is None:
        claim["renamed_to"] = []
    text = json.dumps(claim, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def plain_name(part) -> bool:
    """True when ``part`` is one plain name: not empty, not ``.`` or ``..``, and no ``/``, ``\\``, ``:`` or NUL.

    >>> plain_name("2026-11-27-trim"), plain_name(".."), plain_name("a/b")
    (True, False, False)
    """
    return isinstance(part, str) and part not in ("", ".", "..") and not any(ch in part for ch in "/\\:\0")


def is_run_folder(folder) -> bool:
    """True when ``folder`` (relative to the top of the work tree) is ``docs/test-diet/<one plain name>``.

    >>> is_run_folder("docs/test-diet/2026-11-27-trim"), is_run_folder("tests/unit"), is_run_folder(".")
    (True, False, False)
    """
    parts = folder.split("/") if isinstance(folder, str) else []
    return len(parts) == 3 and tuple(parts[:2]) == RUN_FOLDER_PARENT and plain_name(parts[2])


def is_run_file(path: str, folder: str | None) -> bool:
    """True when ``path`` is a run file of ``folder``: ``ledger.json``, ``report.html``, ``baseline.json``, a proof patch.

    A folder that is not a run folder has no run file.

    >>> folder = "docs/test-diet/a"
    >>> is_run_file(folder + "/proofs/R001.patch", folder), is_run_file(folder + "/extra.py", folder)
    (True, False)
    """
    if not is_run_folder(folder) or not path.startswith(folder + "/"):
        return False
    rest = path[len(folder) + 1:]
    return rest in RUN_FILES or PROOF_FILE_RE.fullmatch(rest) is not None


def outside_paths(top: Path, folder: str | None, expected: str, actual: str) -> list[str]:
    """The paths that differ between the trees ``expected`` and ``actual``, except the run files of ``folder``.

    A tree that git cannot find raises ``MissingObject``: after a failed
    diff, ``git rev-parse`` of a tree ID gives no object (its exit code,
    never its text). A diff that passes found both trees, so it needs no
    check before it. Each other git failure (``GitTimeout``, ``GitMissing``,
    a failed diff of two trees that exist) goes up as the ``TreeError`` that
    it is.
    """
    if not (is_hex(expected) and is_hex(actual)):
        raise MissingObject("a tree of the chain is not in the repository")
    try:
        # changed_paths reads only the tree hash of a TreeId; a tree of the chain has no commit of its own here.
        paths = tree.changed_paths(top, TreeId(commit=expected, tree=expected, clean=True),
                                   TreeId(commit=actual, tree=actual, clean=True))
    except (tree.GitTimeout, tree.GitMissing):
        raise
    except tree.TreeError:
        if any(tree.rev(top, f"{name}^{{tree}}") is None for name in (expected, actual)):
            raise MissingObject("a tree of the chain is not in the repository") from None
        raise
    return [p for p in paths if not is_run_file(p, folder)]


def unknown_fields(check: "Check", label: str | None, value: Mapping, known: tuple[str, ...]) -> None:
    """Add one problem for each key of ``value`` that is not in ``known`` (ruling 31: every level).

    ``known`` is one of the exported field lists; the line names its object, for example "a failing set".
    """
    what = _OBJECT_NAMES[known]
    for name in sorted(set(value) - set(known), key=str):
        check.add(label, f"the field {model.one_line(name)} is not a field of {what}")


def has_text(value) -> bool:
    """True when ``value`` is a string that holds more than white space."""
    return isinstance(value, str) and bool(value.strip())


def is_hex(value) -> bool:
    """True when ``value`` is a git object name: 40 or 64 lowercase hex characters."""
    return isinstance(value, str) and HEX_RE.fullmatch(value) is not None


def protected_renames(row: Mapping) -> list[str]:
    """The new IDs of a row that renames a protected test (ruling 54): no cut row, ``protected``, and ``renamed_to``.

    Such a row needs the approval of a cut (the status proposed) unless the
    new test has the body of the old test (``renamegate``). A new ID that is
    the test of the row renames nothing, so it is left out.

    >>> protected_renames({"id": "a", "mark": "retain", "protected": "security", "renamed_to": ["a", "b"]})
    ['b']
    >>> protected_renames({"id": "a", "mark": "delete", "protected": "security", "renamed_to": ["b"]})
    []
    """
    if row.get("mark") in CUTS or row.get("protected") is None:
        return []
    return [new for new in dict.fromkeys(row.get("renamed_to") or []) if new != row.get("id")]


def file_of(runner: str, test_id: str, holds: Callable[[str], bool] | None = None) -> str | None:
    """The file that holds the test ``test_id`` of ``runner``, as the recorder names it, or None.

    This is the one answer to "the files that hold a test" (ruling 17):
    ``reconcile``, the coverage block, the control and the report call it.
    The rule is the rule of ``ids.normalize``: the ID starts with the file,
    then the separator of the runner. The file of a pytest ID is a ``.py``
    file, or a doctest text file: pytest names its one item with the file
    name, so the ID is ``<path>::<the file name of path>`` (R4-6). Such an
    ID names a doctest text file only when ``holds`` says that the tree
    holds that path, a file that is not ``.py`` (R5-4); with no ``holds``,
    it names no file. The file of a vitest, jest or Playwright ID is a script file. A
    head that is not a relative path inside the root (the recorder then
    gives no file and keeps the class name) gives None. A Go or nextest ID
    holds no file, so it gives None, as does an unknown runner.

    >>> file_of("pytest", "tests/test_a.py::TestX::test_y[a::b]")
    'tests/test_a.py'
    >>> file_of("vitest", "src/a.test.js > group > b"), file_of("jest", "src/a.test.js > b")
    ('src/a.test.js', 'src/a.test.js')
    >>> file_of("playwright", "tests/a.spec.js \u203a group \u203a b")
    'tests/a.spec.js'
    >>> file_of("pytest", "tests.test_a.TestX::test_y") is None, file_of("go", "example.com/m.TestA") is None
    (True, True)
    >>> tree = {"README.md", "docs/test_a.txt"}.__contains__
    >>> file_of("pytest", "README.md::README.md", tree), file_of("pytest", "docs/test_a.txt::test_a.txt", tree)
    ('README.md', 'docs/test_a.txt')
    >>> file_of("pytest", "README.md::README.md") is None, file_of("pytest", "test_a::test_a", tree) is None
    (True, True)
    """
    separator = ids.FILE_SEPARATORS.get(runner)
    if separator is None or not isinstance(test_id, str):
        return None
    head = test_id.split(separator, 1)[0]
    if treelookup.relative_path(head, root=Path(".")) != head:
        return None
    if runner == "pytest":
        if head.endswith(".py"):
            return head
        if holds is not None and test_id == f"{head}{separator}{PurePosixPath(head).name}" and holds(head):
            return head
        return None
    return head if model.SCRIPT_FILE_RE.search(head) else None


def resolve_files(top: Path, tree_hash: str, folder: str, files) -> dict[str, str]:
    """Map each file of ``files`` (as a runner names it) to its path from the top of the work tree.

    Ruling 36: ``reconcile``, its deleted-path rule and the dead-target link
    check call this one function, and the rule is ``treefiles.tree_path``,
    which the pytest lookup of the JUnit reader uses too. A runner names a
    file from its own root, which is often the folder of the gate. In a
    folder that is not the top, a file ``f`` maps to ``folder/f`` when the
    tree ``tree_hash`` holds that path, else to ``f`` when the tree holds
    it; a file that the tree does not hold is not in the map. Give
    ``folder`` as ``treefiles.file_folder(runner, gate folder)``: it is "."
    for a runner whose files are named from the top (go, nextest). At the
    top, each file maps to itself, and no git call runs. A git failure raises
    ``TreeError``.

    >>> resolve_files(Path("."), "ab" * 20, ".", ["tests/test_a.py", None])
    {'tests/test_a.py': 'tests/test_a.py'}
    """
    names = {name for name in files if name}
    if folder in ("", "."):
        return {name: name for name in names}
    paths = treefiles.tree_paths(Path(top), tree_hash)
    found = {name: treefiles.tree_path(paths, folder, name) for name in names}
    return {name: path for name, path in found.items() if path is not None}


def baseline_files(top: Path, base_tree: str, baseline) -> dict[str, str]:
    """The file of each test of the baseline (``baseline.Baseline``), as a path from the top in ``base_tree``.

    Rulings 17 and 36: the one answer to "the files that hold a test" of the
    baseline, for the dead-target link check and the deleted-file rule. The
    root of each file comes from the runner of the baseline
    (``treefiles.FILE_ROOTS``). A test whose file the tree does not hold is
    not in the map.
    """
    paths = resolve_files(top, base_tree, treefiles.file_folder(baseline.runner, baseline.folder),
                          baseline.files.values())
    return {test_id: paths[name] for test_id, name in baseline.files.items() if name in paths}


def private_fields(value, machine: privacy.Machine) -> bool:
    """True when a string in ``value`` (a dict key too) holds a private value of ``machine``.

    ``machine`` is ``privacy.machine_values()``, read one time by the caller.
    """
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if privacy.private_hits(item, machine, allowed=LEDGER_WORDS):
                return True
        elif isinstance(item, Mapping):
            stack += [*item.keys(), *item.values()]
        elif isinstance(item, (list, tuple)):
            stack += list(item)
    return False


def is_link(path) -> bool:
    """True when ``path`` itself is a symbolic link, a Windows junction or another reparse point.

    A missing path is not a link.
    """
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return stat.S_ISLNK(info.st_mode) or is_reparse_point(info)


def refuse_links(base: Path, parts: tuple[str, ...]) -> Path:
    """Return ``base / parts``. Raise ``LinkError`` when a part below ``base`` is a link, or is not one plain name.

    ``base`` is the anchor: a link above it or at it (for example ``/tmp``
    on macOS, or a linked home folder) is allowed. A part that does not
    exist is not a link.
    """
    path = Path(base)
    if not parts:
        raise LinkError("the path has no name below its anchor")
    for part in parts:
        if not plain_name(part):
            raise LinkError("a part of the path is not one plain name")
        path = path / part
        if is_link(path):
            raise LinkError("a part of the path is a link")
    return path


def open_no_link(base: Path, parts: tuple[str, ...]) -> int:
    """Open ``base / parts`` read-only and return the descriptor. Each part below ``base`` must not be a link.

    A part that is a link raises ``LinkError``. A missing part raises
    ``FileNotFoundError``. A file that is not a regular file raises
    ``NotRegularFileError``. The open uses ``O_NOFOLLOW`` where the OS has it,
    and the opened file must be the file that ``lstat`` saw. The caller
    closes the descriptor.
    """
    path = refuse_links(base, parts)
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise NotRegularFileError("the path is not a regular file")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_BINARY", 0))
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise LinkError("the file changed between the check and the open")
    except BaseException:
        os.close(fd)
        raise
    return fd
