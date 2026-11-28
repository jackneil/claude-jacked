"""Tests for ``jacked tests ledger verify`` in a clone that did not run ``ids``: the history check reads only git.

Each earlier batch is history: the applied rows of a batch must be the rows of
that batch in the ledger of its after tree (``batch_history.history_problems``).
The trees of the batch entries and the ledger blobs in those trees are in git,
so the history check gives one result in each clone that holds the commits of
the branch. The baseline of a cut row is a run file too: ``ids`` writes its
evidence (``baseline.json``), and the ledger holds its SHA-256. An object that
verify needs and the clone lacks (a shallow clone, a squash) gives a line that
names the cause and the fix. Each test makes
a real run (real ``collect`` and ``ids``) in clone A and runs ``ledger verify``
in a real ``git clone`` of it.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from jacked.testdiet import privacy, store, tree
from tests._testdiet import git
from tests._testdiet_captures import PRINT, Step, captured, stale_scenarios
from tests.unit.test_testdiet_collect import (
    SHAPE,
    SUBTRACTS,
    apply_batch,
    check_ids,
    invoke,
    ledger_file,
    read_ledger,
    start,
    write_ledger,
)
from tests.unit.test_testdiet_ledger import (
    FAKE_MACHINE,
    RUN_FOLDER,
    World,
    commit_all,
    dead_row,
    make_ledger,
    make_row,
    make_world,
    prove,
)
from tests.unit.test_testdiet_rootdir import _from, _shift

#: The new name of test_subtracts after the rename of batch 1.
RENAMED = "tests/test_calc.py::test_minus"


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    """The sample repository of the ledger tests, with the current folder at its top."""
    found = make_world(tmp_path, monkeypatch)
    monkeypatch.chdir(found.top)
    return found


@pytest.fixture(autouse=True)
def _fixed_machine(monkeypatch):
    """The private values of a fake machine, so no line depends on the host that runs the test."""
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


def _rename_subtracts(world: World):
    def edit():
        path = world.top / "tests" / "test_calc.py"
        path.write_bytes(path.read_bytes().replace(b"def test_subtracts():", b"def test_minus():"))
    return edit


def ready_run(world: World) -> None:
    """A ready ledger through the real flow: batch 1 renames test_subtracts, ids passes, the ledger is committed.

    The one row is a retain rename, so no check of the ledger needs the baseline run of the store.
    """
    rows = [make_row("R001", SUBTRACTS, mark="retain", kind=None, batch=1, renamed_to=[RENAMED])]
    before = start(world, rows)
    after = apply_batch(world, 1, _rename_subtracts(world))
    result = check_ids(before, after, ledger_file(world))
    assert result.exit_code == 0, result.stderr
    commit_all(world.repo, "the ledger of batch 1")


def clone(world: World, target: Path, *options: str) -> Path:
    """A real ``git clone`` of the repository of ``world`` (a file URL, so a ``--depth`` is not ignored)."""
    subprocess.run(["git", "clone", "-q", *options, world.top.as_uri(), str(target)], check=True,
                   capture_output=True, stdin=subprocess.DEVNULL)
    return target


def verify_in(folder: Path, monkeypatch):
    """``jacked tests ledger verify`` of the ledger of the run, in the clone ``folder``."""
    monkeypatch.chdir(folder)
    return invoke("ledger", "verify", str(folder / RUN_FOLDER / "ledger.json"))


def test_ledger_verify_passes_in_a_fresh_clone_for_a_ready_ledger(world, tmp_path, monkeypatch):
    # The owner's threat model: verify reads only git, so a clone with the branch history (a CI checkout too)
    # gives the result of the clone that ran ids. Before, the clone gave the one line of a clone with no check
    # record of the run.
    ready_run(world)
    first = invoke("ledger", "verify", str(ledger_file(world)))
    assert first.exit_code == 0 and first.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."], \
        first.stderr
    result = verify_in(clone(world, tmp_path / "second-clone"), monkeypatch)
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."], result.stderr


#: The start of the line of a batch whose applied rows changed after its ids.
HISTORY = "batch 1: its applied rows are not the rows of batch 1 in the ledger of its after tree (1 change, such as "


def _edit_ledger(world: World, edit) -> None:
    path = ledger_file(world)
    value = json.loads(path.read_bytes())
    edit(value)
    path.write_bytes((json.dumps(value, indent=1, sort_keys=True) + "\n").encode("ascii"))


def _remove_row(value):
    value["rows"] = []


def _edit_row(value):
    value["rows"][0]["renamed_to"] = ["tests/test_calc.py::test_takes"]


def _drop_adds(world: World):
    path = world.top / "tests" / "test_calc.py"
    path.write_bytes(path.read_bytes().replace(b"def test_adds():\n    assert add(1, 2) == 3\n", b""))


#: Each honest mistake of a run after its last ids, as (the change in clone A, the start of the line in clone B).
MISTAKES = {
    "row-removed": (lambda w: _edit_ledger(w, _remove_row), f"jacked tests: {HISTORY}the row R001 is gone)"),
    "row-edited": (lambda w: _edit_ledger(w, _edit_row), f"jacked tests: {HISTORY}the row R001 changed)"),
    "later-commit": (_drop_adds, "jacked tests: the tree of HEAD ("),
}


@pytest.mark.parametrize("name", sorted(MISTAKES))
def test_each_honest_mistake_after_the_last_ids_fails_in_a_fresh_clone(world, tmp_path, monkeypatch, name):
    # The owner's threat model: each pin of an honest mistake fails from git alone, so a clone with no history
    # store gives the line that the clone of the run gives.
    ready_run(world)
    change, start_of_line = MISTAKES[name]
    change(world)
    commit_all(world.repo, f"a mistake after the last ids: {name}")
    first = invoke("ledger", "verify", str(ledger_file(world)))
    result = verify_in(clone(world, tmp_path / "second-clone"), monkeypatch)
    assert result.exit_code == 1 and first.exit_code == 1, result.stderr
    assert any(line.startswith(start_of_line) for line in result.stderr.splitlines()), result.stderr
    assert result.stderr == first.stderr


def test_an_uncommitted_ledger_fails_in_a_fresh_clone(world, tmp_path, monkeypatch):
    ready_run(world)
    second = clone(world, tmp_path / "second-clone")
    path = second / RUN_FOLDER / "ledger.json"
    value = json.loads(path.read_bytes())
    value["rows"] = []
    path.write_bytes((json.dumps(value, indent=1, sort_keys=True) + "\n").encode("ascii"))
    result = verify_in(second, monkeypatch)
    assert result.exit_code == 1, result.stderr
    assert result.stderr.splitlines() == [
        f"jacked tests: the ledger {RUN_FOLDER}/ledger.json in the work tree is not the ledger.json of HEAD: ledger "
        "verify reads the committed ledger, so commit the ledger, then run ledger verify"], result.stderr


def test_a_rootdir_shift_is_refused_by_collect_in_a_fresh_clone(world, tmp_path, monkeypatch):
    # The rootdir check reads the tree of the listing, never the store: a clone with no store refuses the shift.
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    ready_run(world)
    second = clone(world, tmp_path / "second-clone")
    (step,), ((path, code),) = CAPTURE_SCENARIOS["fresh-clone-shift"], captured("clone_verify", "fresh-clone-shift")
    for name, data in step.files.items():
        (second / name).parent.mkdir(parents=True, exist_ok=True)
        (second / name).write_bytes(data)
    commit_all(second, "a test folder with its own pytest config")
    monkeypatch.chdir(second)
    (tmp_path / "captured.txt").write_bytes(path.read_bytes())
    result = invoke("collect", "--runner", "pytest", "--", *PRINT, str(tmp_path / "captured.txt"), str(code))
    assert result.exit_code == 1, result.stderr
    line = _shift("pkg", ".", "test_one.py", _from("pkg/pytest.ini"))
    assert result.stderr.splitlines() == [f"jacked tests: {line}"], result.stderr
    assert store.collection_ids(tree.store_dir(tree.work_tree_top(second))) == set()


def ready_cut_run(world: World) -> None:
    """A ready ledger with a delete row and a speed row of batch 1, through the real flow.

    ids of batch 1 writes the baseline evidence. The speed row keeps test_adds and changes its file; its proof
    names the two commits of the chain, so it is added after ids (a proof is not a part of the claim of a row).
    """
    shape = prove(world, make_row("R001", SHAPE, kind="shape", batch=1), subject="passed")
    speed = make_row("R002", "tests/test_calc.py::test_adds", mark="speed", kind=None, batch=1)
    before = start(world, [shape, speed])
    before_commit = git(world.repo, "rev-parse", "HEAD")

    def edit():
        git(world.repo, "rm", "-q", "tests/test_shape.py")
        path = world.top / "tests" / "test_calc.py"
        path.write_bytes(path.read_bytes() + b"\n# faster\n")
    after = apply_batch(world, 1, edit)
    after_commit = git(world.repo, "rev-parse", "HEAD")
    result = check_ids(before, after, ledger_file(world))
    assert result.exit_code == 0, result.stderr
    value = read_ledger(world)
    blobs = {name: {"path": "tests/test_calc.py", "blob": git(world.repo, "rev-parse", f"{commit}:tests/test_calc.py")}
             for name, commit in (("subject", before_commit), ("after", after_commit))}
    prove(world, value["rows"][1], subject="failed", after="failed", blobs=blobs)
    value["rows"][1]["proof"]["commits"] = {"subject": before_commit, "after": after_commit}
    write_ledger(world, value)
    commit_all(world.repo, "the ledger, the evidence and the speed proof of batch 1")


def test_ledger_verify_passes_in_a_fresh_clone_for_a_ready_ledger_with_a_delete_and_a_speed_row(world, tmp_path,
                                                                                                 monkeypatch):
    # Ruling 53 with the lead's ruling on the baseline: ids commits the baseline evidence as a run file
    # (baseline.json), so a delete row and a speed row need no history store in the clone that verifies them.
    ready_cut_run(world)
    assert (world.ledger_dir / "baseline.json").is_file()
    first = invoke("ledger", "verify", str(ledger_file(world)))
    assert first.exit_code == 0 and first.stderr.splitlines() == ["jacked tests: the ledger is ready: 2 rows."], \
        first.stderr
    result = verify_in(clone(world, tmp_path / "second-clone"), monkeypatch)
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: the ledger is ready: 2 rows."], result.stderr


#: The end of each line for an object of the chain that a clone does not hold (a shallow clone, a squash).
NOT_IN_CLONE = ("is not in this clone, which does not hold the commits of the run: fetch the full history of the branch "
                "(git fetch --unshallow, or fetch-depth: 0 in actions/checkout); a rebase or a squash that drops the "
                "batch commits has the same cause")


def _depth(world: World) -> int:
    """The depth of a clone that holds each commit from the base commit to HEAD."""
    return int(git(world.repo, "rev-list", "--count", f"{world.base_commit}..HEAD")) + 1


def test_a_shallow_clone_that_lacks_the_chain_names_the_cause_and_the_fix_in_each_line(world, tmp_path, monkeypatch):
    # The lead's ruling: refuse only when an object that verify needs is missing, with the cause and the fix. A CI
    # checkout with a depth of 1 lacks the trees of the batches: never a generic failure, and never a pass.
    ready_cut_run(world)
    result = verify_in(clone(world, tmp_path / "shallow", "--depth", "1"), monkeypatch)
    lines = result.stderr.splitlines()
    assert result.exit_code == 1 and lines, result.stderr
    assert all(NOT_IN_CLONE in line for line in lines), result.stderr
    # The proof commits of the speed row are beyond the depth: a shallow clone names the cause for them too.
    assert f"jacked tests: R002: the proof commit subject {NOT_IN_CLONE}" in lines, result.stderr


def test_a_shallow_clone_deep_enough_to_hold_the_chain_passes(world, tmp_path, monkeypatch):
    ready_cut_run(world)
    result = verify_in(clone(world, tmp_path / "deep-enough", "--depth", str(_depth(world))), monkeypatch)
    assert result.exit_code == 0 and result.stderr.splitlines() == ["jacked tests: the ledger is ready: 2 rows."], \
        result.stderr


def test_a_squash_that_drops_the_batch_commits_is_refused_with_the_same_cause(world, tmp_path, monkeypatch):
    ready_cut_run(world)
    branch = git(world.repo, "rev-parse", "--abbrev-ref", "HEAD")
    git(world.repo, "checkout", "-q", "-b", "squashed", world.base_commit)
    git(world.repo, "merge", "-q", "--squash", branch)
    git(world.repo, "commit", "-q", "-m", "the run in one commit")
    result = verify_in(clone(world, tmp_path / "squashed", "--branch", "squashed", "--single-branch"), monkeypatch)
    lines = result.stderr.splitlines()
    # A full clone that lacks a proof commit says that it is not a commit of the repository (the lead's ruling); each
    # tree of the chain that it lacks names the cause and the fix.
    commits = [line for line in lines if "the proof commit" in line]
    assert commits == ["jacked tests: R002: the proof commit subject is not a commit of the repository",
                       "jacked tests: R002: the proof commit after is not a commit of the repository"], result.stderr
    others = [line for line in lines if line not in commits]
    assert result.exit_code == 1 and others and all(NOT_IN_CLONE in line for line in others), result.stderr


def test_a_report_ledger_that_needs_no_missing_object_passes_in_a_shallow_clone(world, tmp_path, monkeypatch):
    # A report ledger is in no commit and has no batch; with base_tree the tree of HEAD, it needs nothing that a
    # clone of depth 1 lacks.
    ready_run(world)
    second = clone(world, tmp_path / "shallow", "--depth", "1")
    folder = Path(tree.common_dir(tree.work_tree_top(second))) / "jacked-test-diet" / "2026-11-28-trim"
    folder.mkdir(parents=True)
    value = make_ledger(None, [make_row("R001", SUBTRACTS, mark="retain", kind=None)],
                        base_tree=git(second, "rev-parse", "HEAD^{tree}"))
    (folder / "ledger.json").write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.chdir(second)
    result = invoke("ledger", "verify", str(folder / "ledger.json"))
    assert result.exit_code == 0, result.stderr


def test_a_dead_target_at_the_edge_of_a_shallow_clone_names_the_cause_not_a_wrong_answer(world, tmp_path,
                                                                                         monkeypatch):
    # The base commit deleted src/legacy.py. In a clone whose edge is the base commit, git sees no parent of it, so
    # the log shows no deletion: verify names the missing history, and never says "was never deleted".
    path = write_ledger(world, make_ledger(world, [dead_row(world, "src/legacy.py")]))
    commit_all(world.repo, "the ledger with a dead-target row")
    assert invoke("ledger", "verify", str(path)).exit_code == 0
    edge = verify_in(clone(world, tmp_path / "edge", "--depth", str(_depth(world))), monkeypatch)
    lines = edge.stderr.splitlines()
    assert edge.exit_code == 1 and any("R002" in line and NOT_IN_CLONE in line for line in lines), edge.stderr
    assert not any("was never deleted" in line for line in lines), edge.stderr
    deep = verify_in(clone(world, tmp_path / "deep", "--depth", str(_depth(world) + 1)), monkeypatch)
    assert deep.exit_code == 0, deep.stderr


#: name: the steps of its capture (tests/fixtures/testdiet/capture_runs.py): the real pytest listing of a test folder
#: with its own config. The live tests of tests/unit/test_testdiet_rootdir.py run real pytest on this behavior.
CAPTURE_SCENARIOS = {
    "fresh-clone-shift": [Step({"pkg/pytest.ini": b"[pytest]\n", "pkg/test_one.py": b"def test_one():\n    pass\n"},
                               ("--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:randomly", "pkg"), "stdout")],
}


def test_the_captures_are_the_runs_of_these_scenarios():
    assert stale_scenarios("clone_verify", CAPTURE_SCENARIOS) == []
