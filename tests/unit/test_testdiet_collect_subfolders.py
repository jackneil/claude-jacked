"""Tests moved from test_testdiet_collect.py, as they were.

The sections: reconcile: the trees.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path

import pytest

from jacked.testdiet import baseline, deletions, ids, listing, store, tree, treefiles
from jacked.testdiet.idset import IdSet, Sides, side_files
from jacked.testdiet.junit import read_junit
from jacked.testdiet.ledger_model import Check, baseline_files, resolve_files
from jacked.testdiet.model import TreeId, one_line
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
from tests.unit.test_testdiet_ledger import BASE_TESTS, GATE, OLD, World, commit_all, make_ledger, make_row

from tests.unit import test_testdiet_collect as _base
from tests.unit.test_testdiet_collect import (
    BASE_IDS,
    IN_SOURCE,
    SHAPE,
    _collection,
    _deletion,
    _run_ref,
    applied,
    check,
    check_ids,
    commit_without,
    drop_shape,
    has_line,
    invoke,
    ledger_file,
    read_ledger,
    shape_row,
    side,
    texts,
    write_ledger,
)

#: The fixtures of test_testdiet_collect.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
here = _base.here
repo = _base.repo
world = _base.world


# --------------------------------------------------------------------------- reconcile: the trees


def test_a_missing_baseline_of_a_dead_target_batch_gives_one_line(world):
    # R2-9: the baseline is read one time, and its reason prints one time.
    row = applied("R002", OLD, kind="dead-target", dead_target="skip", keeper=None)
    problems = check(world, BASE_IDS, BASE_IDS - {OLD}, [row], baseline_run="20261101T000000000000Z-0a0b0c0d")
    lines = [text for text in texts(problems) if "the baseline run is not in the history of this clone" in text]
    assert lines == ["the baseline run is not in the history of this clone, so ids cannot read the baseline that "
                     "this batch needs"]


def test_the_deletion_rule_reads_the_before_tree_of_a_subfolder_gate_one_time(repo, monkeypatch):
    # R2-13: the known files and the in-source files come from one resolve of the before tree.
    (repo.top / "app" / "tests").mkdir(parents=True)
    (repo.top / "app" / "tests" / "test_x.py").write_bytes(b"def test_x():\n    pass\n")
    commit, tree_hash = commit_all(repo.repo, "a subfolder gate")
    first = TreeId(commit=commit, tree=tree_hash, clean=True)
    after = commit_without(repo, "app/tests/test_x.py")
    test_id = "tests/test_x.py::test_x"
    sides = Sides(IdSet(ids=Counter({test_id: 1}), tree=first, command_sha=GATE, states=None,
                        files=frozenset({"tests/test_x.py"}), folder="app", runner="pytest"),
                  IdSet(ids=Counter(), tree=after, command_sha=GATE, states=None, files=frozenset(), folder="app",
                        runner="pytest"))
    calls = []
    real = treefiles.tree_paths
    monkeypatch.setattr(treefiles, "tree_paths", lambda top, tree_id, env=None: calls.append(tree_id) or real(
        top, tree_id, env))
    found = deletions.deleted_problems(sides, Check(ledger=make_ledger(repo, []), place=repo.place), 1, lambda: None)
    assert found == [] and calls.count(tree_hash) == 1


def test_a_vitest_batch_in_a_subfolder_lists_the_before_tree_one_time(repo, monkeypatch):
    # R3-7: side_paths and the vitest in-source check read one listing of the before tree. The R2-13 test patched
    # only treefiles.tree_paths, so it could not see the second "git ls-tree -r" of _vitest_in_source.
    (repo.top / "app" / "src").mkdir(parents=True)
    (repo.top / "app" / "src" / "a.test.js").write_bytes(b"test('a', () => {});\n")
    commit, tree_hash = commit_all(repo.repo, "a vitest gate in app")
    after = commit_without(repo, "app/src/a.test.js")
    test_id = "src/a.test.js > a"
    sides = Sides(IdSet(ids=Counter({test_id: 1}), tree=TreeId(commit=commit, tree=tree_hash, clean=True),
                        command_sha=GATE, states=None, files=frozenset({"src/a.test.js"}), folder="app",
                        runner="vitest"),
                  IdSet(ids=Counter(), tree=after, command_sha=GATE, states=None, files=frozenset(), folder="app",
                        runner="vitest"))
    listed = []
    real = tree.git

    def spy(top, *args, **kwargs):
        if "ls-tree" in args and tree_hash in args:
            listed.append(args)
        return real(top, *args, **kwargs)

    monkeypatch.setattr(tree, "git", spy)
    found = deletions.deleted_problems(sides, Check(ledger=make_ledger(repo, []), place=repo.place), 1, lambda: None)
    assert found == [] and len(listed) == 1, listed


@pytest.mark.parametrize("name", ["src/a b.js", pytest.param("src/a\nb.js", marks=pytest.mark.skipif(
    os.name == "nt", reason="Windows refuses a file name with a newline")), "src/caf\u00e9.js"])
def test_the_vitest_in_source_check_reads_the_body_of_any_path(repo, monkeypatch, name):
    # R2-14: the bodies come from git cat-file --batch on standard input, so no deleted path goes on a command
    # line (Windows limits one to 32,767 characters, and a large batch of script files passed that).
    files = {name: VITEST_IN_SOURCE, "src/b.test.js": b"test('b', () => {});\n"}
    cases = [make_case(f"{name} > adds", name, 0.1), make_case("src/b.test.js > b", "src/b.test.js", 0.1)]
    argvs = []
    real = tree.git

    def recorded(cwd, *args, **kwargs):
        argvs.append(args)
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(tree, "git", recorded)
    assert texts(_deletion(repo, files, cases, name, "vitest")) == [f"batch 1 deletes {one_line(name)}, {IN_SOURCE}"]
    assert not any(name in arg for args in argvs for arg in args if isinstance(arg, str))


VITEST_IN_SOURCE = (b"export const sum = (a, b) => a + b;\n\nif (import.meta.vitest) {\n"
                    b"  const { test, expect } = import.meta.vitest;\n  test('adds', () => expect(sum(1, 2)).toBe(3));\n}\n")


@pytest.mark.parametrize("gone,problem", [("src/sum.js", True), ("src/b.test.js", False)])
def test_a_batch_that_deletes_a_vitest_in_source_file_is_a_problem(repo, gone, problem):
    files = {"src/sum.js": VITEST_IN_SOURCE, "src/b.test.js": b"test('b', () => {});\n"}
    cases = [make_case("src/sum.js > adds", "src/sum.js", 0.1), make_case("src/b.test.js > b", "src/b.test.js", 0.1)]
    found = texts(_deletion(repo, files, cases, gone, "vitest"))
    assert found == ([f"batch 1 deletes {gone}, {IN_SOURCE}"] if problem else [])


#: For each runner: the file as it names it for a gate in the folder app, and the file that it is in the tree.
#: The tree holds app/app/<f> and app/<f>, so a top-relative file that the resolver reads from the gate
#: folder first gives the wrong file.
_NAMED = {"pytest": ("app/test_x.py", "app/app/test_x.py"), "vitest": ("app/a.test.js", "app/app/a.test.js"),
          "jest": ("app/a.test.js", "app/app/a.test.js"), "playwright": ("app/a.spec.js", "app/app/a.spec.js"),
          "go": ("app/x_test.go", "app/x_test.go"), "nextest": ("app/src/lib.rs", "app/src/lib.rs")}


@pytest.mark.parametrize("runner", sorted(_NAMED))
def test_each_runner_resolves_its_files_from_its_own_root_in_an_f_f_tree(repo, runner):
    for _, path in sorted(set(_NAMED.values())):
        for name in (path, path.replace("app/app/", "app/") if path.startswith("app/app/") else "app/" + path):
            (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
            (repo.top / name).write_bytes(b"x\n")
    commit, tree_hash = commit_all(repo.repo, "an F/F/x and F/x tree")
    named, real = _NAMED[runner]
    at = TreeId(commit=commit, tree=tree_hash, clean=True)
    one = IdSet(ids=Counter({"t": 1}), tree=at, command_sha=GATE, states=None, files=frozenset({named}),
                folder="app", runner=runner)
    assert side_files(repo.top, one) == {real}
    run_id = store_run(repo.store, "20261127T100000", exit_code=0, tests=[make_case("t", named, 0.1)], tree=tree_hash,
                       commit=commit, command_sha=GATE, folder="app", runner=runner)
    value, _ = baseline.load_baseline(repo.store, make_ledger(repo, [], base_tree=tree_hash, baseline_run=run_id),
                                      store.read_runs(repo.store))
    assert baseline_files(repo.top, tree_hash, value) == {"t": real}


def test_resolve_files_finds_a_file_of_a_subfolder_gate_in_the_tree(repo):
    (repo.top / "sub" / "tests").mkdir(parents=True)
    (repo.top / "sub" / "tests" / "test_x.py").write_bytes(b"def test_a():\n    pass\n")
    _, tree_hash = commit_all(repo.repo, "a subfolder gate")
    assert resolve_files(repo.top, tree_hash, "sub", {"tests/test_x.py", "tests/test_calc.py", "tests/none.py"}) == {
        "tests/test_x.py": "sub/tests/test_x.py", "tests/test_calc.py": "tests/test_calc.py"}
    assert resolve_files(repo.top, tree_hash, ".", {"tests/none.py", None}) == {"tests/none.py": "tests/none.py"}


PKG = "tests/pkg/test_p.py::test_p"


def _with_pkg(world: World, extra: dict[str, bytes] | None = None) -> TreeId:
    """Commit a test folder tests/pkg with an __init__.py, a conftest.py and one test file."""
    files = {"tests/pkg/__init__.py": b"", "tests/pkg/conftest.py": b"import pytest\n",
             "tests/pkg/test_p.py": b"def test_p():\n    pass\n", **(extra or {})}
    for name, data in files.items():
        (world.top / name).parent.mkdir(parents=True, exist_ok=True)
        (world.top / name).write_bytes(data)
    commit, tree_hash = commit_all(world.repo, "a test folder")
    return TreeId(commit=commit, tree=tree_hash, clean=True)


def _pkg_check(world: World, before: TreeId, after: TreeId, before_ids, after_ids):
    """``reconcile`` of a batch that deletes ``before_ids - after_ids``, each with an applied delete row."""
    rows = [applied(f"R{index:03d}", test_id, kind="shape")
            for index, test_id in enumerate(sorted(set(before_ids) - set(after_ids)), start=1)]
    sides = Sides(side(world, before_ids, tree_hash=before.tree), side(world, after_ids, tree_hash=after.tree))
    return reconcile(sides, make_ledger(world, rows), 1, world.place)


def test_a_batch_that_empties_a_test_folder_can_delete_its_init_and_conftest(repo):
    before = _with_pkg(repo)
    after = commit_without(repo, "tests/pkg")
    assert _pkg_check(repo, before, after, BASE_IDS | {PKG}, BASE_IDS) == []


def test_the_init_and_conftest_of_a_folder_that_stays_or_holds_a_helper_are_problems(repo):
    line = "batch 1 deletes {}, a file that holds no test: a run never deletes production code"
    before = _with_pkg(repo, {"tests/pkg/test_q.py": b"def test_q():\n    pass\n"})
    after = commit_without(repo, "tests/pkg/__init__.py", "tests/pkg/conftest.py", "tests/pkg/test_p.py")
    stays = BASE_IDS | {"tests/pkg/test_q.py::test_q"}
    assert texts(_pkg_check(repo, before, after, stays | {PKG}, stays)) == [
        line.format("tests/pkg/__init__.py"), line.format("tests/pkg/conftest.py")]


def test_a_deleted_helper_of_an_emptied_folder_takes_its_init_and_conftest_with_it(repo):
    line = "batch 1 deletes {}, a file that holds no test: a run never deletes production code"
    before = _with_pkg(repo, {"tests/pkg/helpers.py": b"def make():\n    return 1\n"})
    after = commit_without(repo, "tests/pkg")
    assert texts(_pkg_check(repo, before, after, BASE_IDS | {PKG}, BASE_IDS)) == [
        line.format("tests/pkg/__init__.py"), line.format("tests/pkg/conftest.py"), line.format("tests/pkg/helpers.py")]


def test_an_init_of_a_removed_folder_with_no_test_is_a_problem(repo):
    before = _with_pkg(repo, {"tests/other/__init__.py": b""})
    after = commit_without(repo, "tests/other")
    assert texts(_pkg_check(repo, before, after, BASE_IDS | {PKG}, BASE_IDS | {PKG})) == [
        "batch 1 deletes tests/other/__init__.py, a file that holds no test: a run never deletes production code"]


def test_an_init_of_a_folder_whose_module_stays_is_a_problem(repo):
    # src/pkg keeps mod.py, so the folder stays and its __init__.py is production code.
    before = _with_pkg(repo, {"src/pkg/__init__.py": b"", "src/pkg/mod.py": b"VALUE = 1\n",
                              "src/pkg/test_x.py": b"def test_x():\n    pass\n"})
    after = commit_without(repo, "src/pkg/__init__.py", "src/pkg/test_x.py")
    gone = "src/pkg/test_x.py::test_x"
    assert texts(_pkg_check(repo, before, after, BASE_IDS | {PKG, gone}, BASE_IDS | {PKG})) == [
        "batch 1 deletes src/pkg/__init__.py, a file that holds no test: a run never deletes production code"]


def test_the_real_vitest_listing_omits_the_skipped_test_that_its_report_holds():
    # The premise of ruling 37, from the captured vitest run and listing.
    report = read_junit(fixture_reports("vitest"), root=fixture_project("vitest"), report_root=REPORT_ROOT)
    skipped = [case.id for case in report.tests if case.state == "skipped"]
    assert skipped == ["src/sample.test.js > skipped"]
    listed = listing.ids_from_listing("vitest", fixture_listing("vitest"), root=Path(REPORT_ROOT))
    assert listed and skipped[0] not in listed
    assert "vitest" in ids.LISTING_OMITS_SKIPPED


def test_collect_refuses_vitest_and_names_the_run_ids_of_the_gates(repo, here, tmp_path):
    marker = tmp_path / "ran"
    argv = [sys.executable, "-c", "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('x')", str(marker)]
    result = invoke("collect", "--runner", "vitest", "--", *argv)
    assert result.exit_code == 1 and result.stdout == ""
    assert result.stderr.splitlines() == [
        "jacked tests: collect cannot list the tests of vitest: its listing omits skipped tests, so a collection "
        "cannot show the removal of a skipped test. Use the run IDs of the two gates as the refs of ids "
        "(jacked tests run --kind full), from batch 1 on."]
    assert not marker.exists() and store.collection_ids(repo.store) == set()


def test_vitest_run_refs_pass_batch_1_and_then_a_batch_2_with_a_row_of_a_skipped_test(repo, here):
    # Quality F1, its way forward: with run refs from batch 1, the id_command_sha pin (the gate) holds at
    # batch 2, and a dead-target skip row of a test that is skipped in the baseline passes.
    rows = [shape_row(), make_row("R002", OLD, kind="dead-target", dead_target="skip", batch=2)]
    write_ledger(repo, make_ledger(repo, rows))
    commit, tree_hash = commit_all(repo.repo, "the ledger")
    first = _run_ref(repo, "20261127T100000", TreeId(commit=commit, tree=tree_hash, clean=True), runner="vitest")

    def run_after(number: int, when: str, gone: set[str], edit) -> str:
        edit()
        value = read_ledger(repo)
        for row in value["rows"]:
            if row["batch"] == number:
                row["status"] = "applied"
        write_ledger(repo, value)
        commit, tree_hash = commit_all(repo.repo, f"batch {number}")
        return _run_ref(repo, when, TreeId(commit=commit, tree=tree_hash, clean=True), gone=gone, runner="vitest")

    second = run_after(1, "20261127T110000", {SHAPE}, drop_shape(repo))
    result = check_ids(first, second, ledger_file(repo))
    assert result.exit_code == 0, result.stderr
    assert read_ledger(repo)["id_command_sha"] == "9a" * 32
    commit_all(repo.repo, "the ledger of batch 1")
    third = run_after(2, "20261127T120000", {SHAPE, OLD}, lambda: git(repo.repo, "rm", "-q", "tests/test_old.py"))
    result = check_ids(second, third, ledger_file(repo), batch=2)
    assert result.exit_code == 0, result.stderr
    assert set(read_ledger(repo)["batches"]) == {"1", "2"}


def test_ids_refuses_a_collection_of_vitest_from_batch_1(repo, here):
    # Spec F3: the batch deletes a test that is skipped in the baseline and adds no row. vitest list omits
    # the skipped test on both sides, so two collections show no removal, and the batch passed.
    write_ledger(repo, make_ledger(repo, []))
    commit, tree_hash = commit_all(repo.repo, "the ledger")
    first = TreeId(commit=commit, tree=tree_hash, clean=True)
    (repo.top / "tests" / "test_shape.py").write_bytes(b"def test_shape_one():\n    assert True\n")
    commit, tree_hash = commit_all(repo.repo, "batch 1 deletes a skipped test")
    second = TreeId(commit=commit, tree=tree_hash, clean=True)
    listed = ["src/a.test.js > passes"]
    refs = [_collection(repo, first, listed, "vitest"), _collection(repo, second, listed, "vitest")]
    data = ledger_file(repo).read_bytes()
    result = check_ids(*refs, ledger_file(repo))
    assert result.exit_code == 1
    line = ("it is a collection of vitest, whose listing omits skipped tests: use the run IDs of the two gates as "
            "the refs (jacked tests run --kind full), from batch 1 on")
    assert result.stderr.splitlines() == [f"jacked tests: --before {refs[0]}: {line}",
                                          f"jacked tests: --after {refs[1]}: {line}"]
    assert ledger_file(repo).read_bytes() == data


def test_vitest_run_refs_show_a_skipped_test_that_a_batch_removes(repo, here):
    # With run refs, the removal of a skipped test is a removal: it needs a row.
    write_ledger(repo, make_ledger(repo, []))
    commit, tree_hash = commit_all(repo.repo, "the ledger")
    first = TreeId(commit=commit, tree=tree_hash, clean=True)
    drop_shape(repo)()
    commit, tree_hash = commit_all(repo.repo, "batch 1 deletes the skipped test and adds no row")
    second = TreeId(commit=commit, tree=tree_hash, clean=True)
    skipped = [make_case(test_id, file, 0.0, "skipped" if test_id == SHAPE else state)
               for test_id, file, state in BASE_TESTS]
    before = _run_ref(repo, "20261127T100000", first, runner="vitest", tests=skipped)
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE}, runner="vitest")
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, f"the test {SHAPE} is gone after batch 1")


def test_the_dead_target_link_check_finds_the_test_file_of_a_subfolder_gate(repo):
    files = {"sub/src/gone.py": b"def gone_func():\n    return 1\n",
             "sub/tests/test_gone.py": (b"import pytest\n\ngone = pytest.importorskip(\"gone\")\n\n\n"
                                        b"def test_g():\n    assert gone.gone_func() == 1\n"),
             "sub/tests/test_stay.py": b"def test_s():\n    pass\n"}
    for name, data in files.items():
        (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / name).write_bytes(data)
    commit_all(repo.repo, "a subfolder gate")
    base = commit_without(repo, "sub/src/gone.py")
    gone, stay = "tests/test_gone.py::test_g", "tests/test_stay.py::test_s"
    run_id = store_run(repo.store, "20261127T090000", exit_code=0, tree=base.tree, commit=base.commit,
                       command_sha=GATE, folder="sub",
                       tests=[make_case(gone, "tests/test_gone.py", 1.0, "skipped"),
                              make_case(stay, "tests/test_stay.py", 1.0)])
    after = commit_without(repo, "sub/tests/test_gone.py")
    row = applied("R001", gone, kind="dead-target", dead_target="sub/src/gone.py")
    value = make_ledger(repo, [row], base_tree=base.tree, baseline_run=run_id)
    sides = Sides(side(repo, {gone, stay}, tree_hash=base.tree, folder="sub"),
                  side(repo, {stay}, tree_hash=after.tree, folder="sub"))
    assert reconcile(sides, value, 1, repo.place) == []
    typo = make_ledger(repo, [dict(row, dead_target="sub/src/gone.py::gone_fnuc")], base_tree=base.tree,
                       baseline_run=run_id)
    assert texts(reconcile(sides, typo, 1, repo.place)) == [
        "the name gone_fnuc is not a whole word in sub/tests/test_gone.py, so the dead target is not linked to the test"]
