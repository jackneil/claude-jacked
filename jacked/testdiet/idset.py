"""The two sides of a batch: the test IDs of a collection or of a run, and the files that a batch deleted.

``jacked tests ids`` reads each ref with ``id_set``. A ref is a collection ID
(``jacked tests collect``) or a run ID (``jacked tests run``). Both have the
form of a run ID, so ``id_set`` finds a ref by its folder in the store.
``jacked.testdiet.reconcile`` checks the two sides against the ledger.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from jacked.testdiet import baseline, history, ids, record, store, tree
from jacked.testdiet.ledger_model import file_of, resolve_files
from jacked.testdiet.model import KNOWN_RUNNERS, RunMeta, TreeId, error_text, git_name, one_line, run_cases
from jacked.testdiet.treefiles import file_folder


@dataclass(frozen=True)
class IdSet:
    """The test IDs of one side of a batch: a collection or a run, with its tree and its command.

    ``ids`` is a multiset: the count of each test ID (ruling 38). Two tests
    of vitest or jest can have one title, and the removal of one of them is
    a removal. ``states`` holds the state of each ID for a run, and is None for a
    collection. ``files`` holds the file of each test as the runner names
    it: ``file_of`` of each ID, and for a run also the file of each case.
    ``folder`` is the folder of the command, relative to the top of the
    work tree, so a file can be found in the tree (``side_paths``).
    ``runner`` is the runner of the list command or of the run.
    ``source_files`` holds the files of the in-source tests of the side
    (``ids.in_source``), as the runner names them: production files that a
    batch never deletes (ruling 39). ``cases`` holds the count of the cases
    of each ID of a run in each state (the facts of the rename gate,
    ``renamefacts``), and is None for a collection.
    """

    ids: Counter[str]
    tree: TreeId
    command_sha: str
    states: Mapping[str, str] | None
    files: frozenset[str]
    folder: str = "."
    runner: str = "unknown"
    source_files: frozenset[str] = frozenset()
    cases: Mapping[str, Counter[str]] | None = None


@dataclass(frozen=True)
class Sides:
    """The two sides of one batch: the tests before the batch and the tests after it.

    ``runs`` is the one read of the store that the sides came from
    (``store.read_runs``), so a damaged record warns one time; None makes
    ``reconcile`` read the store.
    """

    before: IdSet
    after: IdSet
    runs: tuple[RunMeta, ...] | None = None


class RefError(ValueError):
    """A ref names no collection and no run that can be a side of the ID check. The message is one line."""


def id_set(store_path: Path, ref: str, runs: Sequence[RunMeta] | None = None) -> IdSet:
    """Return the side that ``ref`` names: a collection ID or a run ID of the store ``store_path``.

    ``runs`` is the one read of the store (``store.read_runs``); None reads it.

    A run must have the kind full (``--kind full``), pass
    ``record.ran_clean``, have a clean tree, and have test data. A collection of a runner whose listing omits skipped tests
    (``ids.LISTING_OMITS_SKIPPED``) is refused: such a runner has run refs
    only, from batch 1 on (ruling 37). A run of a runner whose JUnit omits
    each ``#[ignore]`` test (``ids.RUN_OMITS_IGNORED``, nextest) is refused:
    it has collection refs only (ruling 42). A ref that names no collection and no
    run, or both, a damaged collection, and a run that fails these checks
    raise ``RefError``.
    """
    if not history.is_run_id(ref):
        raise RefError("it is not a collection ID or a run ID (<UTC time>Z-<8 hex characters>)")
    try:
        found = store.read_collection(store_path, ref)
    except (history.DamagedRecordError, OSError) as exc:
        raise RefError(f"its collection cannot be read ({error_text(exc)})") from None
    meta = store.run_meta(store.read_runs(store_path) if runs is None else runs, ref)
    if found is not None and meta is not None:
        raise RefError("it names a collection and a run of the history")
    if found is not None:
        return _collection_side(found)
    if meta is None:
        raise RefError("it is not a collection or a run in the history of this clone")
    return _run_side(store_path, meta)


def _collection_side(found) -> IdSet:
    """The side of the collection ``found`` (``store.Collection``), or ``RefError`` (ruling 37)."""
    if found.runner in ids.LISTING_OMITS_SKIPPED:
        raise RefError(f"it is a collection of {found.runner}, whose listing omits skipped tests: use the run IDs "
                       "of the two gates as the refs (jacked tests run --kind full), from batch 1 on")
    if not found.tree.clean:
        raise RefError("its collection has a tree with changes that are not committed")
    files = {file_of(found.runner, test_id, _listed) for test_id in found.ids} - {None}
    source = {file_of(found.runner, test_id, _listed) for test_id in found.ids
              if ids.in_source(found.runner, test_id)}
    return IdSet(ids=Counter(found.ids), tree=found.tree, command_sha=found.command_sha, states=None,
                 files=frozenset(files), folder=found.folder, runner=found.runner,
                 source_files=frozenset(source - {None}))


def _run_side(store_path: Path, meta: RunMeta) -> IdSet:
    """The side of the run ``meta``: a full run that proves a clean tree, of a known runner that has run refs."""
    if meta.kind != "full":
        # Spec M1: a targeted run selects fewer tests, so it hides a removal. Ruling 40 and the pin of
        # id_command_sha are a second guard, not this one.
        kind = "with no kind" if meta.kind is None else f"of the kind {one_line(meta.kind)}"
        raise RefError(f"it is a run {kind}, not full: each side of a batch is a run of the full gate "
                       "(jacked tests run --kind full)")
    reason = record.ran_clean(meta)
    if reason is None and not meta.tree.clean:
        reason = "its tree has changes that are not committed"
    if reason is None and not meta.command_sha:
        reason = "it has no command SHA"
    data = history.load_tests(store_path, meta.id) if reason is None else None
    if reason is None and data is None:
        reason = "it has no test data"
    if reason is not None:
        raise RefError(f"the run proves no tree: {reason}")
    runner = meta.runner or data.runner
    if runner not in KNOWN_RUNNERS:
        # R4-6: the guards of ids (the rootdir check, the in-source rules) are per runner, so a run of no known runner
        # would skip them.
        raise RefError("its runner is not known (the run has no --runner, and its JUnit report names no runner): "
                       "record the gate with jacked tests run --runner NAME")
    if runner in ids.RUN_OMITS_IGNORED:
        raise RefError(f"it is a run of {runner}, whose JUnit report omits each #[ignore] test: use the collections of "
                       "the JSON listing as the refs (jacked tests collect --runner nextest -- cargo nextest list "
                       "--message-format json), from batch 1 on")
    return _cases_side(meta, runner, data.tests)


def _cases_side(meta: RunMeta, runner: str, tests) -> IdSet:
    """The side of the cases ``tests`` of the run ``meta`` of ``runner``: the count and the states of each ID."""
    states: dict[str, tuple[str, ...]] = {}
    files: set[str] = set()
    source: set[str] = set()
    for case in tests:
        states[case.id] = (*states.get(case.id, ()), case.state)
        named = {case.file, file_of(runner, case.id)} - {None}
        files |= named
        if ids.in_source(runner, case.id):
            source |= named
    cases = run_cases(tests)
    counts = Counter({test_id: sum(found.values()) for test_id, found in cases.items()})
    return IdSet(ids=counts, tree=meta.tree, command_sha=meta.command_sha,
                 states={test_id: baseline.state_of(found_states) for test_id, found_states in states.items()},
                 files=frozenset(files), folder=meta.folder or ".", runner=runner, source_files=frozenset(source),
                 cases=cases)


def _listed(_path: str) -> bool:
    """A collection names each file from its rootdir, so ``path::<its file name>`` names a doctest text file (R5-4).

    The tree check is ``side_paths``: ``resolve_files`` keeps only the paths
    that the tree of the side holds.
    """
    return True


def deleted_paths(top: Path, before: TreeId, after: TreeId) -> list[str]:
    """Return the sorted paths that the tree ``before`` holds and the tree ``after`` does not.

    A rename counts as a deletion of the old path. A git failure, a missing
    tree object too, raises ``TreeError``: an empty list always means that
    no path was deleted.
    """
    code, out = tree.git(Path(top), "diff-tree", "-r", "-z", "--name-only", "--no-renames", "--diff-filter=D",
                         "--end-of-options", before.tree, after.tree)
    if code != 0:
        raise tree.TreeError(f"git diff-tree exited with {code}; a tree object can be missing")
    return sorted(git_name(name) for name in out.split(b"\0") if name)


def side_paths(top: Path, side: IdSet) -> dict[str, str]:
    """Each file of ``side`` (as the runner names it) and its path from the top of the work tree, in its own tree.

    One resolve of the tree: ``IdSet.source_files`` is a part of ``IdSet.files``, so a caller reads the
    in-source files from the same map (R2-13).
    """
    return resolve_files(top, side.tree.tree, file_folder(side.runner, side.folder), side.files)


def side_files(top: Path, side: IdSet) -> set[str]:
    """The files that hold a test of ``side``, as paths from the top of the work tree, in its own tree."""
    return set(side_paths(top, side).values())
