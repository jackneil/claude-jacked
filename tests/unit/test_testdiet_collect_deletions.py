"""Tests moved from test_testdiet_collect.py, as they were.

The sections: reconcile: the trees; prune reaches the collections; a pytest gate whose rootdir is a folder.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

import pytest

from jacked.testdiet import deletions, history, history_prune, store
from jacked.testdiet.idset import IdSet, Sides, id_set
from jacked.testdiet.junit import read_junit
from jacked.testdiet.ledger_model import Check, file_of, resolve_files
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import REPORT_ROOT, fixture_project, fixture_reports, make_case
from tests._testdiet_captures import REPLAY, captured
from tests.unit.test_testdiet_ledger import BASE_TESTS, GATE, OLD, SUBJECT, World, commit_all, make_ledger

from tests.unit import test_testdiet_collect as _base
from tests.unit.test_testdiet_collect import (
    BASE_IDS,
    CAPTURE_SCENARIOS,
    IN_SOURCE,
    LIST_SHA,
    SHAPE,
    SUBTRACTS,
    _SUB_GATE,
    _collection,
    _deletion,
    _replayed_listing,
    _shapes_cases,
    applied,
    apply_batch,
    check_ids,
    collect_id,
    commit_without,
    drop_shape,
    has,
    has_line,
    invoke,
    ledger_file,
    pytest_in_source,
    shape_row,
    side,
    start,
    texts,
)

#: The fixtures of test_testdiet_collect.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
here = _base.here
repo = _base.repo
world = _base.world


# --------------------------------------------------------------------------- reconcile: the trees


def tree_check(world: World, after: TreeId, after_ids, rows):
    sides = Sides(side(world, BASE_IDS), side(world, after_ids, tree_hash=after.tree))
    return reconcile(sides, make_ledger(world, rows), 1, world.place)


def dead(world: World, form: str):
    after = commit_without(world, "tests/test_old.py")
    row = applied("R002", OLD, kind="dead-target", dead_target=form)
    return tree_check(world, after, BASE_IDS - {OLD}, [row])


def test_a_dead_target_path_that_exists_in_base_tree_is_a_problem(repo):
    assert has(dead(repo, "src/calc.py"), "R002", "the dead target src/calc.py is in the base tree, so it is not dead")


def test_a_dead_target_name_that_a_file_of_base_tree_holds_is_a_problem(repo):
    # src/calc.py defines add; tests/test_calc.py and tests/test_keep.py call it.
    assert has(dead(repo, "src/calc.py::add"), "R002", "the name add is in 3 file(s) of the base tree, so it is not dead")


def test_a_dead_target_name_that_the_subject_file_does_not_hold_is_a_problem(repo):
    problems = dead(repo, "src/legacy.py::old_fnuc")
    assert texts(problems) == ["the name old_fnuc is not a whole word in tests/test_old.py, so the dead target is "
                               "not linked to the test"]


@pytest.mark.parametrize("form", ["src/legacy.py", "src/legacy.py::old_func"])
def test_a_dead_target_whose_code_was_gone_before_the_run_passes(repo, form):
    assert dead(repo, form) == []


def test_the_dead_target_check_reads_the_tree_and_not_the_work_tree(repo):
    after = commit_without(repo, "tests/test_old.py")
    # The work tree now holds the dead file again and a test file with no link word; the trees do not.
    (repo.top / "src" / "legacy.py").write_bytes(b"def old_func():\n    return 1\n")
    (repo.top / "tests" / "test_old.py").write_bytes(b"def test_old():\n    assert True\n")
    for form in ("src/legacy.py", "src/legacy.py::old_func"):
        row = applied("R002", OLD, kind="dead-target", dead_target=form)
        assert tree_check(repo, after, BASE_IDS - {OLD}, [row]) == [], form


def test_a_dead_target_row_that_passed_in_the_baseline_is_a_problem_for_ids_too(repo):
    after = commit_without(repo, "tests/test_calc.py")
    gone = {test_id for test_id, file, _ in BASE_TESTS if file == "tests/test_calc.py"}
    rows = [applied("R001", SUBJECT, kind="dead-target", dead_target="src/legacy.py"),
            applied("R002", SUBTRACTS), applied("R003", "tests/test_calc.py::test_flaky", kind="shape")]
    problems = tree_check(repo, after, BASE_IDS - gone, rows)
    assert has(problems, "R001", "passed in the baseline, so it is not a dead target")
    assert not texts(problems, "R002") and not texts(problems, "R003")


def test_a_batch_that_deletes_a_file_with_no_test_is_a_problem(repo):
    after = commit_without(repo, "src/calc.py")
    assert texts(tree_check(repo, after, BASE_IDS, [])) == [
        "batch 1 deletes src/calc.py, a file that holds no test: a run never deletes production code"]


def test_a_batch_that_deletes_a_whole_test_file_passes(repo):
    after = commit_without(repo, "tests/test_shape.py")
    assert tree_check(repo, after, BASE_IDS - {SHAPE}, [applied("R001", SHAPE, kind="shape")]) == []


def test_a_deleted_test_file_that_only_the_baseline_names_holds_a_test(repo):
    # A collection whose IDs give no file (the pytest fallback ID) still finds the file in the baseline.
    after = commit_without(repo, "tests/test_shape.py")
    before = side(repo, BASE_IDS)
    sides = Sides(IdSet(ids=before.ids, tree=before.tree, command_sha=LIST_SHA, states=None, files=frozenset()),
                  side(repo, BASE_IDS - {SHAPE}, tree_hash=after.tree))
    assert reconcile(sides, make_ledger(repo, [applied("R001", SHAPE, kind="shape")]), 1, repo.place) == []
    problems = reconcile(sides, make_ledger(repo, [applied("R001", SHAPE, kind="shape")], baseline_run=None), 1,
                         repo.place)
    assert has(problems, None, "the ledger names no baseline run")
    assert has(problems, None, "batch 1 deletes tests/test_shape.py, a file that holds no test")


def _crate_cases():
    """The passing cases of the captured nextest run: unit tests of the lib in src/lib.rs, and one integration test."""
    project = fixture_project("nextest")
    data = read_junit(fixture_reports("nextest"), root=project, report_root=REPORT_ROOT)
    cases = [case for case in data.tests if case.state == "passed"]
    files = {name: (project / name).read_bytes() for name in ("Cargo.toml", "src/lib.rs", "tests/integration.rs")}
    assert {case.id: case.file for case in cases}["sample tests::passes"] == "src/lib.rs"
    assert {case.id: case.file for case in cases}["sample::integration passes_in_an_integration_test"] == (
        "tests/integration.rs")
    return files, cases


def test_a_batch_that_deletes_a_rust_file_of_unit_tests_is_a_problem(repo):
    # Ruling 39 (quality F3), on the captured nextest report: src/lib.rs holds the lib and its unit tests.
    files, cases = _crate_cases()
    assert texts(_deletion(repo, files, cases, "src/lib.rs", "nextest")) == [f"batch 1 deletes src/lib.rs, {IN_SOURCE}"]


def test_a_batch_that_deletes_a_rust_integration_test_file_passes(repo):
    files, cases = _crate_cases()
    assert _deletion(repo, files, cases, "tests/integration.rs", "nextest") == []


def test_a_batch_that_deletes_a_module_whose_only_test_is_a_doctest_is_a_problem(repo):
    # Spec M2: a doctest of src/calc.py makes the module "a file that holds a test".
    doc = "src/calc.py::calc.add"
    first = TreeId(commit=repo.base_commit, tree=repo.base_tree, clean=True)
    after = commit_without(repo, "src/calc.py")
    sides = Sides(id_set(repo.store, _collection(repo, first, [*BASE_IDS, doc], "pytest")),
                  id_set(repo.store, _collection(repo, after, BASE_IDS, "pytest")))
    row = applied("R001", doc, kind="the-past", keeper=None)
    assert texts(reconcile(sides, make_ledger(repo, [row]), 1, repo.place)) == [pytest_in_source("src/calc.py")]


@pytest.mark.parametrize("gone,problem", [("src/pkg/__init__.py", True), ("src/calc.py", True),
                                          ("tests/test_ok.py", False), ("tests/test_mod.py", False)])
def test_a_batch_cannot_delete_a_production_file_that_holds_a_captured_pytest_test(repo, gone, problem):
    # R2-7 and R2-8, on the captured pytest_shapes run: a doctest in the docstring of a package __init__.py
    # (src/pkg/__init__.py::pkg) and a plain test function in a production module (src/calc.py::test_inline).
    project = fixture_project("pytest_shapes")
    names = ("src/pkg/__init__.py", "src/calc.py", "tests/test_ok.py", "tests/test_mod.py")
    files = {name: (project / name).read_bytes() for name in names}
    found = texts(_deletion(repo, files, _shapes_cases(), gone, "pytest"))
    assert found == ([pytest_in_source(gone)] if problem else [])


@pytest.mark.parametrize("config,body,gone,shown", [
    # pytest-django: the project names tests.py (pytest-django FAQ: python_files = tests.py test_*.py *_tests.py).
    ("pytest.ini", b"[pytest]\npython_files = tests.py test_*.py *_tests.py\n", "app/tests.py", None),
    ("pytest.ini", b"[pytest]\npython_files = check_*.py\n", "tests/check_a.py", None),
    ("pytest.ini", b"[pytest]\npython_files = check_*.py\n", "tests/test_a.py", "check_*.py of pytest.ini"),
    ("pytest.ini", b"[pytest]\npython_files = *.py\n", "tests/test_a.py", "no pattern of pytest.ini"),
    ("pytest.ini", b"[pytest]\npython_files = *.py test_*.py\n", "tests/test_a.py", None),
    ("pytest.ini", b"# no section: pytest still reads this file, with the default\n", "src/calc_check.py",
     "test_*.py *_test.py of pytest.ini"),
    ("pyproject.toml", b"[tool.pytest.ini_options]\npython_files = [\"check_*.py\"]\n", "tests/check_a.py", None),
    ("pyproject.toml", b"[tool.pytest]\npython_files = [\"check_*.py\"]\n", "tests/check_a.py", None),
    ("pyproject.toml", b"[project]\nname = \"x\"\n", "tests/check_a.py", "test_*.py *_test.py of the pytest default"),
    ("pyproject.toml", b"[tool.pytest\n", "tests/check_a.py",
     "test_*.py *_test.py of the pytest default, because pyproject.toml cannot be read"),
    ("pytest.toml", b"[pytest]\npython_files = [\"check_*.py\"]\n", "tests/check_a.py", None),
    ("tox.ini", b"[pytest]\npython_files = check_*.py\n", "tests/check_a.py", None),
    ("setup.cfg", b"[tool:pytest]\npython_files = tests/check_*.py\n", "tests/check_a.py", None),
    ("setup.cfg", b"[metadata]\nname = x\n", "tests/check_a.py", "test_*.py *_test.py of the pytest default"),
])
def test_the_pytest_test_files_come_from_the_python_files_of_the_project_config(repo, config, body, gone, shown):
    # Ruling 41: a .py file of pytest tests that no python_files pattern names is production code.
    files = {config: body, gone: b"def test_one():\n    pass\n", "tests/test_keep2.py": b"def test_k():\n    pass\n"}
    cases = [make_case(f"{gone}::test_one", gone, 0.1), make_case("tests/test_keep2.py::test_k", "tests/test_keep2.py", 0.1)]
    found = texts(_deletion(repo, files, cases, gone, "pytest"))
    assert found == ([] if shown is None else [pytest_in_source(gone, shown)])


@pytest.mark.parametrize("pattern,kept", [("?*.py", False), ("[!t]*.py", False), ("*.py", False),
                                           ("test_*.py", True), ("tests.py", True), ("*_test.py", True)])
def test_a_pattern_that_matches_a_production_name_names_no_test_file(pattern, kept):
    # The ruling 41 amendment: the check reads what a pattern matches, not its syntax (?*.py got past that).
    from jacked.testdiet import pytest_files

    assert pytest_files._patterns(pattern, "ini") == ((pattern,) if kept else ())


@pytest.mark.parametrize("pattern", ["?*.py", "[!t]*.py"])
def test_a_production_module_stays_in_source_under_a_broad_pattern(repo, pattern):
    files = {"pytest.ini": f"[pytest]\npython_files = {pattern}\n".encode(), "src/calc.py": b"def test_one():\n    pass\n",
             "tests/test_keep2.py": b"def test_k():\n    pass\n"}
    cases = [make_case("src/calc.py::test_one", "src/calc.py", 0.1),
             make_case("tests/test_keep2.py::test_k", "tests/test_keep2.py", 0.1)]
    assert texts(_deletion(repo, files, cases, "src/calc.py", "pytest")) == [
        pytest_in_source("src/calc.py", "no pattern of pytest.ini")]


def test_a_batch_commit_that_widens_python_files_deletes_nothing_more(repo):
    # The ruling 41 amendment: a file is a test file only when the config of base_tree names it too.
    for path, data in {"pytest.ini": b"[pytest]\npython_files = test_*.py\n",
                       "tests/check_a.py": b"def test_one():\n    pass\n"}.items():
        (repo.top / path).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / path).write_bytes(data)
    _, base = commit_all(repo.repo, "the base tree: python_files names test_*.py")
    (repo.top / "pytest.ini").write_bytes(b"[pytest]\npython_files = test_*.py check_*.py\n")
    commit, wide = commit_all(repo.repo, "batch 1 widens python_files")
    after = commit_without(repo, "tests/check_a.py")
    test_id = "tests/check_a.py::test_one"
    sides = Sides(IdSet(ids=Counter({test_id: 1}), tree=TreeId(commit=commit, tree=wide, clean=True), command_sha=GATE,
                        states=None, files=frozenset({"tests/check_a.py"}), runner="pytest"),
                  IdSet(ids=Counter(), tree=after, command_sha=GATE, states=None, files=frozenset(), runner="pytest"))
    ledger_value = make_ledger(repo, [], base_tree=base)
    found = deletions.deleted_problems(sides, Check(ledger=ledger_value, place=repo.place), 1, lambda: None)
    assert texts(found) == [pytest_in_source("tests/check_a.py", "test_*.py of pytest.ini, in base_tree")]
    ledger_value["base_tree"] = wide  # the same config in both trees: the file is a test file
    assert deletions.deleted_problems(sides, Check(ledger=ledger_value, place=repo.place), 1, lambda: None) == []


# --------------------------------------------------------------------------- prune reaches the collections


def _old_collection(world: World, when: datetime) -> str:
    collection_id = history.new_run_id(when)
    store.write_collection(world.store, store.Collection(
        id=collection_id, created=when.isoformat(), runner="pytest", folder=".", command_sha=LIST_SHA,
        tree=TreeId(commit=world.base_commit, tree=world.base_tree, clean=True), ids=(SUBJECT,)))
    return collection_id


def test_prune_deletes_the_collections_before_the_date(repo, here):
    old = _old_collection(repo, datetime(2020, 1, 1, 8, tzinfo=timezone.utc))
    kept = collect_id()
    dry = invoke("prune", "--dry-run", "--before", "2021-01-01")
    assert dry.exit_code == 0
    assert f"would delete the collection {old}" in dry.stdout.splitlines()
    assert store.collection_ids(repo.store) == {old, kept}
    real = invoke("prune", "--before", "2021-01-01")
    assert real.exit_code == 0
    assert real.stdout.splitlines() == [f"deleted the collection {old}", "1 run stays in the history.",
                                        "1 collection stays in the history."]
    assert store.collection_ids(repo.store) == {kept}
    assert sorted(p.name for p in (repo.store / "collections").iterdir()) == sorted(
        [f"{kept}.ids.json.gz", f"{kept}.meta.json"])


def test_prune_collections_deletes_an_ids_file_with_no_meta_file_only_after_a_day(repo):
    young_id = history.new_run_id(datetime(2026, 11, 27, 9, tzinfo=timezone.utc))
    old_id = history.new_run_id(datetime(2026, 11, 20, 9, tzinfo=timezone.utc))
    folder = repo.store / "collections"
    folder.mkdir(parents=True)
    for name in (young_id, old_id):
        (folder / f"{name}.ids.json.gz").write_bytes(b"x")
    now = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
    assert history_prune.prune_collections(repo.store, now.date().replace(day=28), now=now) == [old_id]
    assert sorted(p.name for p in folder.iterdir()) == [f"{young_id}.ids.json.gz"]


def test_ids_reads_the_store_one_time_so_a_damaged_record_warns_one_time(repo, here):
    # Quality F4: id_set read the store for each ref, and the baseline read it again.
    before = start(repo, [shape_row()])
    after = apply_batch(repo, 1, drop_shape(repo))
    damaged = history.new_run_id()
    (repo.store / "runs" / f"{damaged}.meta.json").write_bytes(b"not json")
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 0, result.stderr
    assert sum(damaged in line for line in result.stderr.splitlines()) == 1


def test_a_collection_whose_ids_file_is_not_gzip_is_damaged(repo):
    # Quality F6: gzip.BadGzipFile is an OSError, and read_collection says that it raises DamagedRecordError.
    found = _collection(repo, TreeId(commit=repo.base_commit, tree=repo.base_tree, clean=True), [SHAPE], "pytest")
    (repo.store / "collections" / f"{found}.ids.json.gz").write_bytes(b"x")
    with pytest.raises(history.DamagedRecordError):
        store.read_collection(repo.store, found)


def test_a_damaged_collection_is_not_a_ref(repo, here):
    collection_id = start(repo, [])
    meta = repo.store / "collections" / f"{collection_id}.meta.json"
    value = json.loads(meta.read_bytes())
    value["count"] = 99
    meta.write_bytes(json.dumps(value).encode("ascii"))
    with pytest.raises(history.DamagedRecordError):
        store.read_collection(repo.store, collection_id)
    result = check_ids(collection_id, collection_id, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, f"--before {collection_id}: its collection cannot be read (DamagedRecordError")


def test_a_collection_that_prune_cannot_delete_gives_exit_1_and_one_line(repo, here, monkeypatch):
    kept = collect_id()

    def refuse(store_path, before, *, now=None, dry_run=False):
        raise history_prune.PruneError([], [(f"{kept}.meta.json", "PermissionError")])

    monkeypatch.setattr(history_prune, "prune_collections", refuse)
    result = invoke("prune", "--before", "2099-01-01")
    assert result.exit_code == 1
    assert f"jacked tests: cannot delete {kept}.meta.json (PermissionError)" in result.stderr.splitlines()
    assert "1 collection stays in the history." in result.stdout.splitlines()


# --------------------------------------------------------------------------- a pytest gate whose rootdir is a folder


def _sub_gate(repo, monkeypatch, name: str):
    """Write the files of the scenario ``name`` that the tree does not hold yet, and give the captured JUnit file of
    the real pytest gate in sub (its rootdir there) to jacked tests run. Return the meta and the cases of the run."""
    files = CAPTURE_SCENARIOS[name][0].files
    for file_name in set(files) - set(_SUB_GATE):
        (repo.top / file_name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / file_name).write_bytes(files[file_name])
    monkeypatch.chdir(repo.top / "sub")
    (path, code), = captured("pytest_configs", name)
    (repo.top.parent / "captured.xml").write_bytes(path.read_bytes())
    result = invoke("run", "--kind", "full", "--runner", "pytest", "--", *REPLAY, str(repo.top.parent / "captured.xml"),
                    "{junit}", str(code))
    assert result.exit_code == 0, result.stderr
    meta = next(history.iter_runs(repo.store))
    return meta, history.load_tests(repo.store, meta.id).tests


def test_a_pytest_gate_whose_rootdir_is_a_subfolder_records_the_ids_of_its_listing(repo, here, monkeypatch):
    for name, data in _SUB_GATE.items():
        (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / name).write_bytes(data)
    commit_all(repo.repo, "a pytest gate with its rootdir in sub")
    meta, cases = _sub_gate(repo, monkeypatch, "sub-gate-run")
    assert (meta.folder, meta.verdict, meta.tree_changed, meta.tree.clean) == ("sub", "passed", False, True)
    listed = store.read_collection(repo.store, collect_id(*_replayed_listing(repo, "sub-gate-list"))).ids
    assert sorted(case.id for case in cases) == sorted(listed) == [
        "tests/test_x.py::TestGroup::test_b", "tests/test_x.py::test_a", "tests/test_y.py::test_c[1]",
        "tests/test_y.py::test_c[2]"]
    # The file is as pytest names it, the input of the one resolver (ruling 36).
    assert all(case.file == file_of("pytest", case.id) for case in cases)
    resolved = resolve_files(repo.top, meta.tree.tree, "sub", {case.file for case in cases})
    assert resolved == {"tests/test_x.py": "sub/tests/test_x.py", "tests/test_y.py": "sub/tests/test_y.py"}


def test_a_pytest_gate_in_a_subfolder_with_a_new_file_that_is_not_committed_records_its_listing_ids(
        repo, here, monkeypatch):
    for name, data in _SUB_GATE.items():
        (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / name).write_bytes(data)
    commit_all(repo.repo, "a pytest gate with its rootdir in sub")
    # The recorded tree of a dirty work tree holds the new file through the objects of the run.
    meta, cases = _sub_gate(repo, monkeypatch, "sub-gate-new-file-run")
    assert (meta.folder, meta.tree.clean) == ("sub", False)
    assert "tests/test_new.py::test_n" in {case.id for case in cases}
    # No case keeps a class-name ID (tests.test_new::test_n): each one is path::name, as the listing prints it.
    assert all(case.id.startswith("tests/") and ".py::" in case.id for case in cases), sorted(c.id for c in cases)
    assert len(cases) == 5


def test_a_recorded_tree_that_git_cannot_list_gives_one_line_and_no_file(repo, capsys):
    from jacked.testdiet.treefiles import TreeView

    view = TreeView(repo.top, "ab" * 20, "sub")
    assert view.find("tests/test_x.py") is None and view.paths == frozenset()
    lines = [line for line in capsys.readouterr().err.splitlines() if "cannot be listed" in line]
    assert len(lines) == 1 and "keeps its class name in its ID" in lines[0]
