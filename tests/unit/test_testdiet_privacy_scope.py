"""Tests for the scope of the privacy check of a ledger: which machine looks for the login, and on which rows.

The full check (the home path, the host name and the login of the machine) runs where a run file is written, and
on the machine that recorded the ledger:

- ``jacked tests ids`` checks each row of the ledger and each proof patch that exists, not only the rows that it
  counts. The counted-row rule never filters a privacy problem.
- ``jacked tests ledger baseline`` checks the ledger and its proof patches before it writes anything.
- ``jacked tests ledger verify`` runs the full check when the history store of this machine holds a record that the
  ledger names (the baseline run, or a ref of a batch). Another machine (a CI runner, a clone with no store) looks for
  the home path and the host name only.
"""

from __future__ import annotations

import dataclasses

import pytest

from jacked.testdiet import ledger, privacy
from tests._testdiet import git
from tests.unit.test_testdiet_baseline_file import GITHUB, _runner_world
from tests.unit.test_testdiet_clone_verify import clone, verify_in
from tests.unit.test_testdiet_collect import (
    SUBTRACTS,
    apply_batch,
    check_ids,
    collect_id,
    invoke,
    ledger_file,
    read_ledger,
    start,
    write_ledger,
)
from tests.unit.test_testdiet_ledger import (
    FAKE_MACHINE,
    KEEPER,
    SUBJECT,
    World,
    commit_all,
    make_ledger,
    make_row,
    make_world,
    prove,
    record,
    texts,
)

#: The login of FAKE_MACHINE before an at sign: a private value for the full check only.
LOGIN_MAIL = f"ask {FAKE_MACHINE.login}@example.com"
LOGIN_PATCH = f"--- a/srv/{FAKE_MACHINE.login}/x.py\n+++ b/srv/{FAKE_MACHINE.login}/x.py\n".encode()
SHAPE = "tests/test_shape.py::test_shape_one"


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    found = make_world(tmp_path, monkeypatch)
    monkeypatch.chdir(found.top)
    return found


@pytest.fixture(autouse=True)
def _fixed_machine(monkeypatch):
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


def _cut_shape(world: World):
    return lambda: git(world.repo, "rm", "-q", "tests/test_shape.py")


def _shape_row(world: World) -> dict:
    return prove(world, make_row("R001", SHAPE, kind="shape", batch=1), subject="passed")


# --------------------------------------------------------------------------- ids: every row, every patch


def test_ids_refuses_a_proposed_row_that_holds_the_login(world):
    proposed = make_row("R002", SUBJECT, keeper=KEEPER, status="proposed", detects=LOGIN_MAIL)
    before = start(world, [_shape_row(world), proposed])
    result = check_ids(before, apply_batch(world, 1, _cut_shape(world)), ledger_file(world))
    assert result.exit_code == 1
    assert "jacked tests: R002: the field detects holds a private value of this machine" in result.stderr.splitlines()
    assert FAKE_MACHINE.login not in result.stderr


def test_ids_refuses_a_row_of_a_later_batch_that_holds_the_login(world):
    later = make_row("R002", SUBTRACTS, mark="retain", kind=None, batch=2, detects=LOGIN_MAIL)
    before = start(world, [_shape_row(world), later])
    result = check_ids(before, apply_batch(world, 1, _cut_shape(world)), ledger_file(world))
    assert result.exit_code == 1
    assert "jacked tests: R002: the field detects holds a private value of this machine" in result.stderr.splitlines()


def test_ids_refuses_the_proof_patch_of_a_proposed_row_that_holds_the_login(world):
    proposed = prove(world, make_row("R002", SUBJECT, keeper=KEEPER, status="proposed"), subject="failed",
                     keeper="failed", patch=LOGIN_PATCH)
    before = start(world, [_shape_row(world), proposed])
    result = check_ids(before, apply_batch(world, 1, _cut_shape(world)), ledger_file(world))
    assert result.exit_code == 1
    assert "jacked tests: R002: the proof patch file holds a private value of this machine" in \
        result.stderr.splitlines(), result.stderr


# --------------------------------------------------------------------------- ledger baseline: before it writes


@pytest.mark.parametrize("where", ["row", "patch"])
def test_ledger_baseline_refuses_a_proposals_only_ledger_that_holds_the_login(world, where):
    row = make_row("R001", SUBJECT, keeper=KEEPER, status="proposed")
    if where == "row":
        row["detects"] = LOGIN_MAIL
    else:
        row = prove(world, row, subject="failed", keeper="failed", patch=LOGIN_PATCH)
    path = write_ledger(world, make_ledger(world, [row], evidence=False))
    commit_all(world.repo, "the proposals")
    kept = path.read_bytes()
    result = invoke("ledger", "baseline", str(path))
    assert result.exit_code == 1
    line = ("the field detects holds a private value of this machine" if where == "row"
            else "the proof patch file holds a private value of this machine")
    assert result.stderr.splitlines() == [f"jacked tests: R001: {line}"], result.stderr
    assert not (world.ledger_dir / "baseline.json").exists()
    assert path.read_bytes() == kept


def test_ledger_baseline_writes_the_evidence_of_a_clean_proposals_only_ledger(world):
    path = write_ledger(world, make_ledger(world, [make_row("R001", SUBJECT, keeper=KEEPER, status="proposed")],
                                           evidence=False))
    commit_all(world.repo, "the proposals")
    result = invoke("ledger", "baseline", str(path))
    assert result.exit_code == 0, result.stderr
    assert (world.ledger_dir / "baseline.json").is_file()


# --------------------------------------------------------------------------- verify: the recording machine


def test_an_evidence_edit_after_the_last_ids_fails_verify_on_the_recording_machine(world, tmp_path, monkeypatch):
    before = start(world, [_shape_row(world)])
    assert check_ids(before, apply_batch(world, 1, _cut_shape(world)), ledger_file(world)).exit_code == 0
    commit_all(world.repo, "the ledger of batch 1 and its evidence")
    assert invoke("ledger", "verify", str(ledger_file(world))).exit_code == 0
    value = read_ledger(world)
    value["rows"][0]["detects"] = LOGIN_MAIL  # an evidence field: no part of the claim, so ids is not stale
    write_ledger(world, value)
    commit_all(world.repo, "an evidence edit after ids")
    here = invoke("ledger", "verify", str(ledger_file(world)))
    assert here.exit_code == 1
    assert here.stderr.splitlines() == ["jacked tests: R001: the field detects holds a private value of this machine"]
    # A clone with no history store is not the recording machine: it looks for the home path and the host only.
    other = verify_in(clone(world, tmp_path / "second-clone"), monkeypatch)
    assert other.exit_code == 0, other.stderr


def test_the_recording_machine_looks_for_its_login_at_verify(world):
    value = _runner_world(world)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(privacy, "machine_values", lambda: GITHUB)
        problems = ledger.verify_ledger(value, world.place)
    assert "the field detects holds a private value of this machine" in texts(problems, "R001")
    assert "the proof patch file holds a private value of this machine" in texts(problems, "R001")
    assert "the baseline evidence holds a private value of this machine" in texts(problems, None)


def test_a_hosted_runner_with_no_store_passes_the_login_of_a_test_path(world, tmp_path):
    value = _runner_world(world)
    elsewhere = dataclasses.replace(world.place, store=tmp_path / "no-store")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(privacy, "machine_values", lambda: GITHUB)
        assert ledger.verify_ledger(value, elsewhere) == []


# --------------------------------------------------------------------------- verify: any record that the ledger names


def _retain_only(world: World, ref: str) -> dict:
    """A ledger with no baseline run: one retain row with the login, and one batch whose refs are ``ref``."""
    row = make_row("R001", SUBTRACTS, mark="retain", kind=None, batch=1, detects=LOGIN_MAIL)
    entry = {"before": world.base_tree, "after": world.base_tree, "before_ref": ref, "after_ref": ref}
    return make_ledger(None, [row], baseline_run=None, batches={"1": entry})


@pytest.mark.parametrize("kind", ["run", "collection"])
def test_a_ledger_with_no_baseline_run_gets_the_full_check_where_a_ref_was_recorded(world, kind):
    # The lead's F2 ruling of the second pass: the store of this machine holds a record that the ledger names, so this
    # is the recording machine, also for a ledger of retain rows only. A collection ref counts as a run ref does (my
    # reading: the refs of a pytest ledger are collections).
    ref = record(world, "20261126T110000") if kind == "run" else collect_id()
    value = _retain_only(world, ref)
    assert ledger.records_here(world.place, value)
    assert "the field detects holds a private value of this machine" in texts(
        ledger.verify_ledger(value, world.place), "R001")


def test_a_ledger_whose_records_are_not_in_this_store_gets_the_home_and_host_check(world):
    value = _retain_only(world, "20261126T110000000000Z-0a0b0c0d")
    assert not ledger.records_here(world.place, value)
    assert "the field detects holds a private value of this machine" not in texts(
        ledger.verify_ledger(value, world.place), "R001")

