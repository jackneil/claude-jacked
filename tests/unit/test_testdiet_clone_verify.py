"""Tests for ``jacked tests ledger verify`` in a clone that did not run ``ids``: the history check reads only git.

Each earlier batch is history: the applied rows of a batch must be the rows of
that batch in the ledger of its after tree (``batch_history.history_problems``).
The trees of the batch entries and the ledger blobs in those trees are in git,
so the history check gives one result in each clone that holds the commits of
the branch. The baseline check is not git-only: a delete, consolidate, speed or
fix row needs the baseline run, which is in the history store of the clone that
recorded it. A shallow clone lacks the trees of the chain. Each test makes a
real run (real ``collect`` and ``ids``) in clone A and runs ``ledger verify``
in a real ``git clone`` of it.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from jacked.testdiet import privacy, store, tree
from tests.unit.test_testdiet_collect import (
    SUBTRACTS,
    apply_batch,
    check_ids,
    invoke,
    ledger_file,
    start,
)
from tests.unit.test_testdiet_ledger import FAKE_MACHINE, RUN_FOLDER, World, commit_all, make_row, make_world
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
    for name, data in {"pkg/pytest.ini": b"[pytest]\n", "pkg/test_one.py": b"def test_one():\n    pass\n"}.items():
        (second / name).parent.mkdir(parents=True, exist_ok=True)
        (second / name).write_bytes(data)
    commit_all(second, "a test folder with its own pytest config")
    monkeypatch.chdir(second)
    argv = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:randomly", "pkg"]
    result = invoke("collect", "--runner", "pytest", "--", *argv)
    assert result.exit_code == 1, result.stderr
    line = _shift("pkg", ".", "test_one.py", _from("pkg/pytest.ini"))
    assert result.stderr.splitlines() == [f"jacked tests: {line}"], result.stderr
    assert store.collection_ids(tree.store_dir(tree.work_tree_top(second))) == set()


def test_a_ready_cut_ledger_needs_its_baseline_run_so_a_fresh_clone_gives_the_baseline_lines(world, tmp_path,
                                                                                             monkeypatch):
    # The limit of the threat-model change: the baseline run of a cut is a record of the history store, not of git.
    from tests.unit.test_testdiet_ledger import covered_row, make_ledger

    row = covered_row(world)
    path = ledger_file(world)
    path.write_bytes((json.dumps(make_ledger(world, [row]), indent=1, sort_keys=True) + "\n").encode("ascii"))
    commit_all(world.repo, "a ready ledger with one cut row")
    first = invoke("ledger", "verify", str(path))
    assert first.exit_code == 0 and first.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."], \
        first.stderr
    result = verify_in(clone(world, tmp_path / "second-clone"), monkeypatch)
    assert result.exit_code == 1, result.stderr
    assert result.stderr.splitlines() == [
        "jacked tests: the baseline run is not in the history of this clone",
        "jacked tests: R001: a delete row needs a baseline that proves the base tree"], result.stderr


def test_a_shallow_clone_lacks_the_trees_of_the_chain(world, tmp_path, monkeypatch):
    # A CI checkout with a depth of 1 holds only the newest commit, so verify needs the full history of the branch.
    ready_run(world)
    result = verify_in(clone(world, tmp_path / "shallow", "--depth", "1"), monkeypatch)
    assert result.exit_code == 1, result.stderr
    assert result.stderr.splitlines() == [
        "jacked tests: a tree of the chain is not in the repository (the before tree of batch 1 or base_tree)",
        "jacked tests: the final tree of the chain is not in the repository",
        "jacked tests: batch 1: the after tree of its entry is not in the repository, so ids and ledger verify cannot "
        "read the rows that ids checked for that batch"], result.stderr
