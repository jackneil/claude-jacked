"""Tests moved from test_testdiet_collect.py, as they were.

The sections: R2-1: earlier batches are history; the gaps of spec M6 and quality F8.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from jacked.testdiet import history, listing, store
from jacked.testdiet.idset import RefError, Sides, id_set
from jacked.testdiet.junit import read_junit
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import (
    REPORT_ROOT,
    fixture_listing,
    fixture_project,
    fixture_reports,
    git,
    make_case,
    store_run,
)
from tests.unit.test_testdiet_ledger import (
    BASE_TESTS,
    GATE,
    KEEPER,
    OLD,
    SUBJECT,
    commit_all,
    make_ledger,
    make_row,
)

from tests.unit import test_testdiet_collect as _base
from tests.unit.test_testdiet_collect import (
    BASE_IDS,
    NEW,
    SHAPE,
    SUBTRACTS,
    _batch_1_done,
    _batch_with_run_refs,
    _run_ref,
    _shapes_cases,
    applied,
    apply_batch,
    check,
    check_ids,
    collect_id,
    drop_shape,
    drop_subtracts,
    has,
    has_line,
    ledger_file,
    read_ledger,
    shape_row,
    side,
    start,
    texts,
    write_ledger,
)

#: The fixtures of test_testdiet_collect.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
here = _base.here
repo = _base.repo
world = _base.world


# --------------------------------------------------------------------------- R2-1: earlier batches are history


_NOT_FULL = {"targeted": "it is a run of the kind targeted, not full", None: "it is a run with no kind, not full"}


@pytest.mark.parametrize("kind", ["targeted", None])
@pytest.mark.parametrize("flag", ["--before", "--after"])
def test_ids_refuses_a_run_ref_that_is_not_full_at_batch_1(repo, here, flag, kind):
    # Spec M1, its second half: the recorded kind of a run ref must be full. Ruling 40 is a second guard.
    first, second = _batch_with_run_refs(repo)
    before = _run_ref(repo, "20261127T100000", first, **({"kind": kind} if flag == "--before" else {}))
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE}, **({"kind": kind} if flag == "--after" else {}))
    data = ledger_file(repo).read_bytes()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    ref = before if flag == "--before" else after
    assert result.stderr.splitlines() == [
        f"jacked tests: {flag} {ref}: {_NOT_FULL[kind]}: each side of a batch is a run of the full gate (jacked "
        "tests run --kind full)"]
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_a_targeted_run_ref_at_a_later_batch(repo, here):
    rows = [shape_row(), make_row("R002", OLD, kind="dead-target", dead_target="skip", batch=2)]
    write_ledger(repo, make_ledger(repo, rows))
    commit, tree_hash = commit_all(repo.repo, "the ledger")
    first = _run_ref(repo, "20261127T100000", TreeId(commit=commit, tree=tree_hash, clean=True))

    def run_after(number: int, when: str, gone: set[str], edit, **kw) -> str:
        edit()
        value = read_ledger(repo)
        for row in value["rows"]:
            if row["batch"] == number:
                row["status"] = "applied"
        write_ledger(repo, value)
        commit, tree_hash = commit_all(repo.repo, f"batch {number}")
        return _run_ref(repo, when, TreeId(commit=commit, tree=tree_hash, clean=True), gone=gone, **kw)

    second = run_after(1, "20261127T110000", {SHAPE}, drop_shape(repo))
    assert check_ids(first, second, ledger_file(repo)).exit_code == 0
    commit_all(repo.repo, "the ledger of batch 1")
    third = run_after(2, "20261127T120000", {SHAPE, OLD}, lambda: git(repo.repo, "rm", "-q", "tests/test_old.py"),
                      kind="targeted")
    result = check_ids(second, third, ledger_file(repo), batch=2)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        f"jacked tests: --after {third}: it is a run of the kind targeted, not full: each side of a batch is a run "
        "of the full gate (jacked tests run --kind full)"]
    assert set(read_ledger(repo)["batches"]) == {"1"}


def test_two_run_refs_of_the_full_gate_pass_and_give_the_keeper_states(repo, here):
    first, second = _batch_with_run_refs(repo)
    before = _run_ref(repo, "20261127T100000", first)
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE})
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 0, result.stderr
    assert read_ledger(repo)["id_command_sha"] == "9a" * 32


@pytest.mark.parametrize("case", ["failed", "no-data", "tree-changed", "not-clean", "interrupted"])
def test_ids_refuses_a_run_ref_that_is_red_partial_or_of_a_changed_tree(repo, here, case):
    first, second = _batch_with_run_refs(repo)
    bad = {"failed": {"exit_code": 1}, "no-data": {"tests": None}, "tree-changed": {"tree_changed": True},
           "not-clean": {"clean": False}, "interrupted": {"interrupted": True}}[case]
    before = _run_ref(repo, "20261127T100000", first, **bad)
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE})
    data = ledger_file(repo).read_bytes()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"jacked tests: --before {before}: the run proves no tree: ")
    cause = {"failed": "its verdict is failed", "no-data": "its verdict is no-data",
             "tree-changed": "the gate changed the tree", "not-clean": "its tree has changes that are not committed",
             "interrupted": "the user stopped the run"}[case]
    assert line.endswith(cause)
    assert ledger_file(repo).read_bytes() == data


def test_ids_writes_the_batch_entry_only_on_a_pass(repo, here):
    before = start(repo, [shape_row()])
    after = apply_batch(repo, 1, lambda: (repo.top / "tests" / "test_shape.py").write_bytes(
        b"def test_shape_one():\n    assert True\n\n\ndef test_shape_two():\n    assert True\n"))
    data = ledger_file(repo).read_bytes()
    failed = check_ids(before, after, ledger_file(repo))
    assert failed.exit_code == 1
    assert has_line(failed, "R001: the row deletes the test tests/test_shape.py::test_shape_one")
    assert has_line(failed, "the test tests/test_shape.py::test_shape_two is new after batch 1")
    assert ledger_file(repo).read_bytes() == data
    assert "batches" not in json.loads(data) or json.loads(data)["batches"] == {}
    unknown = check_ids("20261127T100000000000Z-00000000", after, ledger_file(repo))
    assert unknown.exit_code == 1 and "is not a collection or a run in the history" in unknown.stderr
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_a_ledger_that_is_not_the_ledger_file_of_a_run_folder(repo, here):
    before = start(repo, [shape_row()])
    other = repo.top / "ledger.json"
    other.write_bytes(ledger_file(repo).read_bytes())
    for path in (other, repo.ledger_dir / "copy.json"):
        path.write_bytes(ledger_file(repo).read_bytes())
        result = check_ids(before, before, path)
        assert result.exit_code == 1 and "the ledger must be the file ledger.json of a run folder" in result.stderr


def test_ids_checks_the_name_of_the_ledger_before_it_reads_the_file(repo, here):
    # Quality F10: a file with another name is refused for its place, and its bytes are never read.
    before = start(repo, [shape_row()])
    odd = repo.ledger_dir / "notes.json"
    odd.write_bytes(b"this is not JSON")
    result = check_ids(before, before, odd)
    assert result.exit_code == 1
    assert "the ledger must be the file ledger.json of a run folder" in result.stderr
    assert "cannot be read" not in result.stderr


def test_a_batch_1_collection_of_one_file_lacks_the_baseline_ids(world):
    # Ruling 40 (spec M1, quality F11): a narrower selection hides each removal outside it.
    skipped = {OLD, "tests/test_keep.py::test_skipped_keeper"}
    narrow = BASE_IDS - {SUBJECT, SUBTRACTS}
    assert texts(check(world, narrow, narrow, [])) == [
        f"the before side of batch 1 lacks 2 test IDs of the baseline run, such as {SUBJECT}: use the selection of "
        "the full gate, because a narrower selection hides a removal"]
    assert check(world, narrow, narrow, [], batch=2) == []
    # The skipped tests of the baseline get their own line: a listing can omit them, so run refs see them.
    assert texts(check(world, BASE_IDS - skipped, BASE_IDS - skipped, [])) == [
        f"the before side of batch 1 lacks 2 test IDs that are skipped in the baseline run, such as {sorted(skipped)[0]}: a "
        "listing can omit a skipped test (a module that pytest skips at import, for example), so use the run IDs of "
        "the two gates as the refs (jacked tests run --kind full)"]


def test_the_captured_module_skip_is_a_skipped_test_that_the_listing_omits():
    module = [case for case in _shapes_cases() if case.id == "tests/test_mod.py"]
    assert [(case.state, case.file) for case in module] == [("skipped", "tests/test_mod.py")]
    listed = listing.ids_from_listing("pytest", fixture_listing("pytest_shapes"), root=fixture_project("pytest_shapes"))
    assert "tests/test_mod.py" not in listed and "tests/test_ok.py::test_ok" in listed


def test_a_module_that_pytest_skips_at_import_needs_run_refs(world):
    # The captured shape (pytest_shapes, pytest 9.2.0): a module-level skip is a JUnit test with the ID of the
    # file, skipped, and the --collect-only -q listing has no line for it.
    module = "tests/test_mod.py"
    tests = [make_case(test_id, file, 1.0, state) for test_id, file, state in BASE_TESTS]
    captured = [case for case in _shapes_cases() if case.id == module]
    run_id = store_run(world.store, "20261127T090000", exit_code=0, tests=[*tests, *captured],
                       tree=world.base_tree, commit=world.base_commit, command_sha=GATE)
    problems = check(world, BASE_IDS, BASE_IDS, [], baseline_run=run_id)
    assert texts(problems) == [
        f"the before side of batch 1 lacks 1 test ID that is skipped in the baseline run, such as {module}: a "
        "listing can omit a skipped test (a module that pytest skips at import, for example), so use the run IDs of "
        "the two gates as the refs (jacked tests run --kind full)"]
    with_runs = Sides(side(world, [*BASE_IDS, module], states={}), side(world, [*BASE_IDS, module], states={}))
    assert reconcile(with_runs, make_ledger(world, [], baseline_run=run_id), 1, world.place) == []


def test_a_baseline_run_of_a_dotted_folder_matches_its_listing_at_batch_1(world):
    # R2-19, on the captured pytest_dotted run: the JUnit IDs of tests/api.v2/test_x.py are its listing IDs, so the
    # ruling 40 line does not blame a narrow selection (before the fix, the IDs kept the class name).
    project = fixture_project("pytest_dotted")
    dotted = [case for case in read_junit(fixture_reports("pytest_dotted"), root=project, report_root=REPORT_ROOT).tests
              if "test_x" in case.id]
    listed = [test_id for test_id in listing.ids_from_listing("pytest", fixture_listing("pytest_dotted"), root=project)
              if "test_x" in test_id]
    tests = [make_case(test_id, file, 1.0, state) for test_id, file, state in BASE_TESTS]
    run_id = store_run(world.store, "20261127T090000", exit_code=0, tests=[*tests, *dotted],
                       tree=world.base_tree, commit=world.base_commit, command_sha=GATE)
    before = [*BASE_IDS, *listed]
    assert len(listed) == 2 and check(world, before, before, [], baseline_run=run_id) == []


def test_ids_refuses_a_narrow_list_command_at_batch_1(repo, here):
    narrow = [sys.executable, "-c", "print('tests/test_shape.py::test_shape_one')"]
    write_ledger(repo, make_ledger(repo, []))
    commit_all(repo.repo, "the ledger")
    before = collect_id(*narrow)
    result = check_ids(before, before, ledger_file(repo))
    assert result.exit_code == 1
    shown = [test_id for test_id, _, state in BASE_TESTS if state != "skipped" and test_id != SHAPE]
    assert has_line(result, f"the before side of batch 1 lacks {len(shown)} test IDs of the baseline run")
    assert has_line(result, "the before side of batch 1 lacks 2 test IDs that are skipped in the baseline run")


@pytest.mark.parametrize("edit", ["new-row", "batch", "status"])
def test_ids_refuses_rows_that_are_not_the_rows_of_the_after_commit(repo, here, edit):
    # Ruling 40 (quality F10, spec M5): ids checks the rows of the committed batch, never an edit after it.
    rows = [shape_row(), make_row("R002", SUBTRACTS, kind="shape", batch=2)]
    before = start(repo, rows)
    after = apply_batch(repo, 1, drop_shape(repo))
    value = read_ledger(repo)
    if edit == "new-row":
        value["rows"].append(make_row("R009", OLD, kind="shape", batch=1, status="applied"))
    elif edit == "batch":
        value["rows"][1]["batch"] = 1
    else:
        value["rows"][1]["status"] = "applied"
    write_ledger(repo, value)
    data = ledger_file(repo).read_bytes()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, "the rows of the ledger are not the rows of the ledger in the tree of --after")
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_an_after_tree_with_no_ledger(repo, here):
    before = start(repo, [shape_row()])
    name = ledger_file(repo).relative_to(repo.top).as_posix()
    exclude = repo.repo / ".git" / "info" / "exclude"
    kept = exclude.read_bytes() if exclude.exists() else b""
    git(repo.repo, "rm", "-q", "--cached", name)
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_bytes(kept + f"/{name}\n".encode())
    drop_shape(repo)()
    git(repo.repo, "commit", "-q", "-m", "batch 1 with no ledger")
    after = collect_id()
    exclude.write_bytes(kept)
    commit_all(repo.repo, "the ledger again")
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, "the tree of --after holds no ledger.json in the run folder")


def test_a_gate_in_a_subfolder_matches_its_deleted_test_file_from_the_top(repo, here, monkeypatch):
    (repo.top / "sub" / "tests").mkdir(parents=True)
    (repo.top / "sub" / "tests" / "test_x.py").write_bytes(b"def test_a():\n    pass\n\n\ndef test_b():\n    pass\n")
    (repo.top / "sub" / "tests" / "test_y.py").write_bytes(b"def test_c():\n    pass\n")
    base_commit, base_tree = commit_all(repo.repo, "a subfolder gate")
    # The baseline: a run of the gate in sub, which names its files from sub.
    cases = [make_case("tests/test_x.py::test_a", "tests/test_x.py", 0.1),
             make_case("tests/test_x.py::test_b", "tests/test_x.py", 0.1),
             make_case("tests/test_y.py::test_c", "tests/test_y.py", 0.1)]
    baseline_run = store_run(repo.store, "20261127T080000", exit_code=0, tests=cases, tree=base_tree,
                             commit=base_commit, command_sha=GATE, folder="sub")
    rows = [make_row("R001", "tests/test_x.py::test_a", kind="shape", batch=1),
            make_row("R002", "tests/test_x.py::test_b", kind="shape", batch=1)]
    write_ledger(repo, make_ledger(repo, rows, base_tree=base_tree, baseline_run=baseline_run))
    commit_all(repo.repo, "the ledger")
    monkeypatch.chdir(repo.top / "sub")
    before = collect_id()
    assert store.read_collection(repo.store, before).folder == "sub"
    git(repo.repo, "rm", "-q", "sub/tests/test_x.py")
    value = read_ledger(repo)
    for row in value["rows"]:
        row["status"] = "applied"
    write_ledger(repo, value)
    commit_all(repo.repo, "batch 1")
    after = collect_id()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 0, result.stderr


# --------------------------------------------------------------------------- the gaps of spec M6 and quality F8


def test_ids_refuses_a_batch_2_before_that_differs_from_the_after_of_batch_1(repo, here):
    _batch_1_done(repo)
    keep = repo.top / "tests" / "test_keep.py"
    keep.write_bytes(keep.read_bytes() + b"\n# a change between the batches\n")
    commit_all(repo.repo, "a change between the batches")
    moved = collect_id()
    later = apply_batch(repo, 2, drop_subtracts(repo))
    result = check_ids(moved, later, ledger_file(repo), batch=2)
    assert result.exit_code == 1
    assert has_line(result, "the tree of --before differs from the after tree of batch 1 outside the run files: "
                            "1 path, such as tests/test_keep.py")


def test_an_added_id_that_only_an_earlier_batch_names_is_a_problem(world):
    # Ruling 3, its added-ID half: the renamed_to of a row of batch 1 is history at batch 2.
    early = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW], batch=1)
    assert has(check(world, BASE_IDS, BASE_IDS | {NEW}, [early], batch=2), None, f"the test {NEW} is new after batch 2")


def test_a_batch_that_removes_the_keeper_of_an_earlier_row_is_a_problem(world):
    # Quality F8 (b): the keeper of a covered cut of batch 1 must stay after batch 2. This also kills the
    # mutant "counted_rows reads only batch N".
    first = applied("R001", SUBTRACTS, kind="covered", keeper=KEEPER, batch=1)
    second = applied("R002", KEEPER, kind="shape", keeper=None, batch=2)
    problems = check(world, BASE_IDS - {SUBTRACTS}, BASE_IDS - {SUBTRACTS, KEEPER}, [first, second], batch=2)
    assert texts(problems, "R001") == [f"the keeper {KEEPER} is not in the tests after batch 2"]


@pytest.mark.parametrize("case", ["planned", "earlier", "not-retain"])
def test_a_restore_needs_an_applied_retain_row_of_the_batch(world, case):
    over = {"planned": {"status": "planned", "batch": 2}, "earlier": {"status": "applied", "batch": 1},
            "not-retain": {"status": "applied", "batch": 2}}[case]
    row = make_row("R001", SHAPE, "fix" if case == "not-retain" else "retain", None,
                   restore_reason="it guards a real bug", **over)
    assert has(check(world, BASE_IDS - {SHAPE}, BASE_IDS, [row], batch=2), None, f"the test {SHAPE} is new after batch 2")


@pytest.mark.parametrize("case", ["failed", "no-data", "tree-changed"])
def test_ids_refuses_an_after_run_ref_that_is_red_or_partial(repo, here, case):
    # Quality F8 (a): the bad run is the after side, the realistic case (a red after gate).
    first, second = _batch_with_run_refs(repo)
    bad = {"failed": {"exit_code": 1}, "no-data": {"tests": None}, "tree-changed": {"tree_changed": True}}[case]
    before = _run_ref(repo, "20261127T100000", first)
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE}, **bad)
    data = ledger_file(repo).read_bytes()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"jacked tests: --after {after}: the run proves no tree: ")
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_a_batch_that_deletes_production_code(repo, here):
    before = start(repo, [])
    after = apply_batch(repo, 1, lambda: git(repo.repo, "rm", "-q", "src/calc.py"))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, "batch 1 deletes src/calc.py, a file that holds no test: a run never deletes production code")


def test_a_ref_that_names_a_collection_and_a_run_is_refused(repo):
    run_id = store_run(repo.store, "20261127T100000", exit_code=0, tests=[make_case(SHAPE, "tests/test_shape.py", 1)],
                       tree=repo.base_tree, commit=repo.base_commit, command_sha=GATE)
    store.write_collection(repo.store, store.Collection(
        id=run_id, created="2026-11-27T10:00:00+00:00", runner="pytest", folder=".", command_sha=GATE,
        tree=TreeId(commit=repo.base_commit, tree=repo.base_tree, clean=True), ids=(SHAPE,)))
    with pytest.raises(RefError, match="it names a collection and a run of the history"):
        id_set(repo.store, run_id)


@pytest.mark.parametrize("runner", ["unknown", None])
def test_a_run_ref_whose_runner_is_not_known_is_refused(repo, runner):
    # R4-6: a run with no --runner whose JUnit root names no runner (ids.detect_runner gives "unknown") skipped the
    # pytest guards of ids (the rootdir check, the in-source rule). Such a run is no ref.
    from tests._testdiet import store_run as _store_run

    run_id = _store_run(repo.store, "20261127T100000", exit_code=0, tests=[make_case(SHAPE, "tests/test_shape.py", 1)],
                        tree=repo.base_tree, commit=repo.base_commit, command_sha=GATE, runner=runner or "unknown")
    if runner is None:
        meta_path = next(Path(repo.store, "runs").glob(f"{run_id}.meta.json"))
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["runner"] = None
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(RefError, match="its runner is not known"):
        id_set(repo.store, run_id)


def test_ids_refuses_an_after_ref_whose_tree_is_not_in_the_repository(repo, here):
    before = start(repo, [shape_row()])
    real = store.read_collection(repo.store, before)
    ghost = store.Collection(id=history.new_run_id(), created=real.created, runner="pytest", folder=".",
                             command_sha=real.command_sha, tree=TreeId(commit="ab" * 20, tree="cd" * 20, clean=True),
                             ids=real.ids)
    store.write_collection(repo.store, ghost)
    result = check_ids(before, ghost.id, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, "the tree of --after is not in the repository")
