"""The end-to-end tests of the ID check of ``ids`` on a real repository, and of the command ``ids``.

The rules of each row and of the test IDs, on data in memory, are in test_testdiet_idrules_rows.py and
test_testdiet_idrules.py. The tests here need git or the store: a vitest report with two tests of one title, and
the protected rename gate, which reads the bodies of the tests.
"""

from __future__ import annotations


from jacked.testdiet import ledger, store, tree
from jacked.testdiet.idset import Sides, id_set
from jacked.testdiet.junit import read_junit
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import REPORT_ROOT, fixture_project, fixture_reports, git, store_run
from tests.unit.test_testdiet_idrules_rows import _onto_line
from tests.unit.test_testdiet_ledger import (
    GATE,
    KEEPER,
    SUBJECT,
    World,
    commit_all,
    make_ledger,
    make_row,
)

from tests.unit import test_testdiet_collect as _base
from tests.unit.test_testdiet_collect import (
    BASE_IDS,
    SUBTRACTS,
    applied,
    apply_batch,
    check,
    check_ids,
    collect_id,
    drop_shape,
    ledger_file,
    lister,
    read_ledger,
    shape_row,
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


# --------------------------------------------------------------------------- reconcile: the test IDs


DUPLICATE = "src/duplicate.test.js > group > reads a number"


def _duplicate_sides(world: World, tmp_path) -> tuple[Sides, str]:
    """Run refs from the captured vitest_duplicate report: before has two tests with one title, after has one.

    Both sides go through the recorder's own reader and the store. The after
    report is the captured report without its second element of that title.
    """
    report = fixture_reports("vitest_duplicate")[0]
    text = report.read_text(encoding="utf-8")
    start_tag = '<testcase classname="src/duplicate.test.js" name="group &gt; reads a number"'
    second = text.index(start_tag, text.index(start_tag) + 1)
    end = text.index("</testcase>", second) + len("</testcase>")
    after_report = tmp_path / "after.xml"
    after_report.write_text(text[:second] + text[end:], encoding="utf-8")
    root = fixture_project("vitest_duplicate")
    found = []
    for when, path in (("20261127T100000", report), ("20261127T110000", after_report)):
        data = read_junit([path], root=root, report_root=REPORT_ROOT)
        found.append(store_run(world.store, when, exit_code=0, tests=list(data.tests), tree=world.base_tree,
                               commit=world.base_commit, command_sha=GATE, runner="vitest"))
    return Sides(id_set(world.store, found[0]), id_set(world.store, found[1])), found[0]


def test_a_vitest_batch_that_removes_one_of_two_tests_with_one_title_needs_a_row(world, tmp_path):
    # Spec F4, ruling 38: the two sides hold the same IDs, but one test of the two is gone.
    sides, baseline_run = _duplicate_sides(world, tmp_path)
    problems = reconcile(sides, make_ledger(world, [], baseline_run=baseline_run), 1, world.place)
    assert texts(problems) == [f"1 of the 2 tests with the ID {DUPLICATE} is gone after batch 1, and no applied "
                               "delete, consolidate or rename row of batch 1 names it"]
    row = applied("R001", DUPLICATE, kind="duplicate", keeper="src/duplicate.test.js > passes")
    assert reconcile(sides, make_ledger(world, [row], baseline_run=baseline_run), 1, world.place) == []


def test_a_protected_rename_onto_a_test_that_already_exists_gets_the_count_line_and_the_gate_line(world):
    # Ruling 54: the protected form of a rename onto a test that is there (test_testdiet_idrules_rows.py) is also a
    # rename onto another body (test_adds_again), so it needs the approval. The gate reads the two bodies from git.
    row = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[KEEPER], protected="security")
    gate = (f"the row renames the protected test {SUBJECT} to {KEEPER}, and the body of the new test is not the body "
            "of the old test apart from its name: a rename of a protected test that changes more than its name needs "
            "the approval of a cut, so give the row the status proposed and keep the test as it is")
    assert texts(check(world, BASE_IDS, BASE_IDS - {SUBJECT}, [row]), "R001") == [_onto_line(SUBJECT, KEEPER), gate]


# --------------------------------------------------------------------------- ids: the command


def test_ids_accepts_a_before_that_differs_from_the_expected_only_in_the_run_folder(repo, here):
    before = start(repo, [shape_row()])
    assert git(repo.repo, "diff", "--name-only", repo.base_commit, "HEAD") == "docs/test-diet/2026-11-27-trim/ledger.json"
    after = apply_batch(repo, 1, drop_shape(repo))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: batch 1 checked; commit the ledger and its baseline evidence "
                                          "docs/test-diet/2026-11-27-trim/baseline.json before the next collect."]
    value = read_ledger(repo)
    assert value["batches"] == {"1": {"before": store.read_collection(repo.store, before).tree.tree,
                                      "after": store.read_collection(repo.store, after).tree.tree,
                                      "before_ref": before, "after_ref": after}}
    assert value["id_command_sha"] == tree.command_sha(lister(), folder=".")


def test_ids_refuses_a_before_that_differs_outside_the_run_folder(repo, here):
    write_ledger(repo, make_ledger(repo, [shape_row()]))
    (repo.top / "README.md").write_bytes(b"changed\n")
    commit_all(repo.repo, "the ledger and a change")
    before = collect_id()
    after = apply_batch(repo, 1, drop_shape(repo))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["jacked tests: the tree of --before differs from base_tree outside the run "
                                          "files: 1 path, such as README.md"]


def test_the_after_ref_of_the_last_batch_is_a_valid_before(repo, here):
    second = make_row("R002", SUBTRACTS, kind="shape", batch=2)
    before = start(repo, [shape_row(), second])
    after = apply_batch(repo, 1, drop_shape(repo))
    assert check_ids(before, after, ledger_file(repo)).exit_code == 0
    commit_all(repo.repo, "the ledger of batch 1")

    def drop_subtracts():
        path = repo.top / "tests" / "test_calc.py"
        text = path.read_bytes().replace(b"def test_subtracts():\n    assert sub(3, 2) == 1\n", b"")
        path.write_bytes(text)

    later = apply_batch(repo, 2, drop_subtracts)
    result = check_ids(after, later, ledger_file(repo), batch=2)
    assert result.exit_code == 0, result.stderr
    assert set(read_ledger(repo)["batches"]) == {"1", "2"}
    assert read_ledger(repo)["batches"]["2"]["before_ref"] == after
    # The chain that ids wrote is a chain that ledger verify accepts: no problem of the ledger itself.
    # (The rows have no proofs, so their own lines are expected.)
    commit_all(repo.repo, "the ledger of batch 2")
    problems = ledger.verify_ledger(read_ledger(repo), repo.place)
    assert [p.text for p in problems if p.row is None] == []
    assert {p.row for p in problems} <= {"R001", "R002"}
