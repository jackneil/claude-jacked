"""Tests moved from test_testdiet_ledger.py, as they were.

The sections: dead targets; proofs; privacy; load and save.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from jacked.testdiet import ledger, ledger_proofs, ledger_rows, privacy, treefiles
from jacked.testdiet.privacy import Machine
from tests._testdiet import git, skip_or_fail_in_ci

from tests.unit import test_testdiet_ledger as _base
from tests.unit.test_testdiet_ledger import (
    KEEPER,
    OLD,
    SUBJECT,
    World,
    _link_or_skip,
    _write,
    blob,
    cases,
    commit_all,
    covered_row,
    dead_row,
    make_ledger,
    make_row,
    prove,
    record,
    texts,
)

#: The fixtures of test_testdiet_ledger.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
repo = _base.repo
store = _base.store
world = _base.world


#: The real function, kept before the autouse fixture replaces it.
_REAL_MACHINE_VALUES = privacy.machine_values


# --------------------------------------------------------------------------- dead targets


@pytest.mark.parametrize("form", ["skip", "src/legacy.py", "src/legacy.py::old_func"])
def test_a_complete_dead_target_row_on_a_green_baseline_is_ready(store, repo, form):
    assert ledger.verify_ledger(make_ledger(store, [dead_row(store, form)]), store.place) == []


@pytest.mark.parametrize("form,checks", [("skip", 0), ("src/legacy.py::old_func", 0), ("src/legacy.py", 1)])
def test_the_dead_target_check_asks_for_a_tree_only_after_a_read_fails(store, monkeypatch, form, checks):
    # F5 of the review: the check ran git rev-parse for base_tree and for the tree of each row before any read. Now a
    # tree is checked only after a read of it gives no answer: a path form reads "no such path" from the base tree,
    # so it asks one time whether that tree is there; the other forms ask nothing on the happy path.
    value = make_ledger(store, [dead_row(store, form)])
    asked = []
    real = treefiles.has_tree
    monkeypatch.setattr(treefiles, "has_tree", lambda top, tree_hash: (
        asked.append(tree_hash) if sys._getframe(1).f_globals["__name__"].endswith("deadtarget") else None)
        or real(top, tree_hash))
    assert ledger.verify_ledger(value, store.place) == []
    assert len(asked) == checks, asked


def test_a_skip_row_whose_test_is_skipped_in_each_recorded_run_is_ready(store):
    record(store, "20261120T090000")
    record(store, "20261120T100000", command_sha="f1" * 32, machine_id=None, source="record")
    record(store, "20261121T090000", tests=None)
    record(store, "20261122T090000", tests=[])
    assert ledger.verify_ledger(make_ledger(store, [dead_row(store)]), store.place) == []


def test_a_skip_row_whose_test_passed_in_one_recorded_run_is_refused(store):
    older = record(store, "20261120T090000", command_sha="f1" * 32, tests=cases({OLD: "passed"}))
    problems = ledger.verify_ledger(make_ledger(store, [dead_row(store)]), store.place)
    assert (f"the test {OLD} is passed in the recorded run {older}; a dead-target cut needs a test that never "
            "passed, and a skipped test that stays skipped in each run") in texts(problems, "R002")


@pytest.mark.parametrize("form", ["src/legacy.py", "src/legacy.py::old_func"])
def test_a_path_form_row_whose_test_passed_or_ran_in_one_recorded_run_is_refused(store, form):
    for when, state in (("20261120T090000", "passed"), ("20261120T100000", "failed")):
        older = record(store, when, tests=cases({OLD: state}))
        problems = ledger.verify_ledger(make_ledger(store, [dead_row(store, form)]), store.place)
        assert any(f"is {state} in the recorded run {older}" in t for t in texts(problems, "R002")), state


@pytest.mark.parametrize("form", ["skip", "src/legacy.py", "src/legacy.py::old_func"])
def test_a_pass_on_an_older_tree_does_not_block_a_dead_target_cut(store, form):
    older_tree = git(store.repo, "rev-parse", "HEAD~1^{tree}")
    record(store, "20261120T090000", tree=older_tree, commit=git(store.repo, "rev-parse", "HEAD~1"),
           tests=cases({OLD: "passed"}))
    record(store, "20261121T090000", tests=cases())
    assert ledger.verify_ledger(make_ledger(store, [dead_row(store, form)]), store.place) == []


def test_a_skip_form_row_whose_test_is_not_skipped_in_the_baseline_is_refused(store):
    run_id = record(store, "20261126T110000", tests=cases({OLD: "passed"}))
    problems = ledger.verify_ledger(make_ledger(store, [dead_row(store)], baseline_run=run_id), store.place)
    assert any("passed in the baseline, so it is not a dead target" in t for t in texts(problems, "R002"))


def test_a_skipped_path_form_row_needs_the_unskip_proof(store):
    row = make_row("R002", OLD, kind="dead-target", dead_target="src/legacy.py")
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert "the row needs a proof by the method unskip" in texts(problems, "R002")


def test_a_skip_row_whose_unskipped_test_passed_is_refused(store):
    row = make_row("R002", OLD, kind="dead-target", dead_target="skip")
    problems = ledger.verify_ledger(make_ledger(store, [prove(store, row, method="unskip", subject="passed")]),
                                    store.place)
    assert "the proof needs subject failed, and it has passed" in texts(problems, "R002")


def test_a_passing_test_with_a_path_form_dead_target_is_refused(store):
    row = prove(store, make_row("R001", SUBJECT, kind="dead-target", dead_target="src/legacy.py"),
                method="unskip", subject="failed")
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert any("passed in the baseline, so it is not a dead target" in t for t in texts(problems, "R001"))


def test_a_dead_target_row_without_dead_target_in_a_form_is_refused(store):
    for value in (None, "", "::old_func", "src/legacy.py::", "src/legacy.py::old func", "../src/legacy.py"):
        row = prove(store, make_row("R002", OLD, kind="dead-target", dead_target=value), method="unskip",
                    subject="failed")
        problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
        assert "a dead-target row needs dead_target: skip, a path, or path::name" in texts(problems, "R002"), value


@pytest.mark.parametrize("value, fragment", [
    ("src/never.py", "was never deleted"),
    ("src/calc.py", "is in the base tree"),
    ("src/legacy_other.py", "was never deleted"),
    ("src/calc.py::add", "is in 3 file(s) of the base tree"),
    ("src/legacy.py::old_fun", "is not a whole word in tests/test_old.py"),
])
def test_a_path_form_that_is_not_dead_or_not_linked_is_refused(store, value, fragment):
    problems = ledger.verify_ledger(make_ledger(store, [dead_row(store, value)]), store.place)
    assert any(fragment in t for t in texts(problems, "R002")), texts(problems)


def test_a_path_whose_stem_is_not_in_the_test_file_is_not_linked(store):
    git(store.repo, "rm", "-q", "src/calc.py")
    _write(store.repo, {"src/other.py": b"x = 1\n"})
    commit, _ = commit_all(store.repo, "drop calc")
    git(store.repo, "rm", "-q", "src/other.py")
    commit, tree_value = commit_all(store.repo, "drop other")
    world = World(**{**store.__dict__, "base_commit": commit, "base_tree": tree_value})
    world.baseline = record(world, "20261126T120000")
    problems = ledger.verify_ledger(make_ledger(world, [dead_row(world, "src/other.py")]), world.place)
    assert any("the stem other is not a whole word in tests/test_old.py" in t for t in texts(problems, "R002"))


# --------------------------------------------------------------------------- proofs


@pytest.mark.parametrize("kind", ["covered", "duplicate"])
def test_a_delete_whose_keeper_passed_on_the_defect_is_refused(store, kind):
    row = prove(store, make_row("R001", SUBJECT, kind=kind, keeper=KEEPER), subject="failed", keeper="passed")
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert texts(problems, "R001") == ["the proof needs keeper failed, and it has passed"]


def test_a_shape_delete_whose_test_failed_on_the_defect_is_refused(store):
    row = prove(store, make_row("R001", SUBJECT, kind="shape"), subject="failed")
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert texts(problems, "R001") == ["the proof needs subject passed, and it has failed"]
    prove(store, row, subject="passed")
    assert ledger.verify_ledger(make_ledger(store, [row]), store.place) == []


def test_a_refactor_proof_of_a_test_kind_delete_needs_the_rest_to_pass(store):
    row = prove(store, make_row("R001", SUBJECT, kind="test"), method="refactor", subject="failed", rest="failed")
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert texts(problems, "R001") == ["the proof needs rest passed, and it has failed"]
    prove(store, row, method="refactor", subject="failed", rest="passed")
    assert ledger.verify_ledger(make_ledger(store, [row]), store.place) == []
    prove(store, row, method="defect", subject="passed")
    assert ledger.verify_ledger(make_ledger(store, [row]), store.place) == []
    prove(store, row, method="unskip", subject="failed")
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert "a test row needs the proof method defect or refactor" in texts(problems, "R001")


def test_a_the_past_row_needs_no_proof(store):
    row = make_row("R001", SUBJECT, kind="the-past")
    assert ledger.verify_ledger(make_ledger(store, [row]), store.place) == []


def test_a_speed_row_whose_new_form_passed_on_the_defect_is_refused(store):
    row = prove(store, make_row("R001", SUBJECT, mark="speed", kind=None), subject="failed", after="passed",
                blobs={"subject": {"path": "tests/test_calc.py",
                                   "blob": blob(store.repo, store.base_tree, "tests/test_calc.py")},
                       "after": {"path": "tests/test_calc.py",
                                 "blob": blob(store.repo, store.base_tree, "tests/test_calc.py")}})
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert texts(problems, "R001") == ["the proof needs after failed, and it has passed"]


def test_a_speed_row_needs_the_two_commits_of_the_chain(store):
    row = prove(store, make_row("R001", SUBJECT, mark="speed", kind=None), subject="failed", after="failed",
                blobs={"subject": {"path": "tests/test_calc.py",
                                   "blob": blob(store.repo, store.base_tree, "tests/test_calc.py")},
                       "after": {"path": "tests/test_calc.py",
                                 "blob": blob(store.repo, store.base_tree, "tests/test_calc.py")}})
    assert ledger.verify_ledger(make_ledger(store, [row]), store.place) == []
    row["proof"]["commits"] = {"subject": store.base_commit}
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert "the proof needs commits with a subject and an after commit" in texts(problems, "R001")
    row["proof"]["commits"] = {"subject": store.base_commit, "after": "ab" * 20}
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    # The lead's ruling: a full clone that lacks a commit ID gives "is not a commit of the repository" (a typo, for
    # example); only a shallow clone gives the cause and the fix (test_testdiet_clone_verify.py).
    assert "the proof commit after is not a commit of the repository" in texts(problems, "R001")


#: The refusal of a stale digest names the command that prints the digest of the row as it is now.
DIGEST_LINE = ("the row_digest of the proof is not the digest of the row as it is now (jacked tests ledger digest "
               "prints it): run the proof again on the row, and write that digest with the result")


def test_a_proof_of_an_older_form_of_the_row_is_refused(store):
    row = covered_row(store)
    row["keeper"] = "tests/test_calc.py::test_subtracts"
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert (DIGEST_LINE in texts(problems, "R001"))


def test_row_digest_reads_only_the_fields_of_the_claim():
    row = make_row("R001", SUBJECT, keeper=KEEPER)
    digest = ledger.row_digest(row)
    assert digest == ledger.row_digest({**row, "detects": "other text", "status": "applied", "batch": 3})
    for field, value in (("id", "x"), ("mark", "consolidate"), ("kind", "shape"), ("keeper", "y"),
                         ("renamed_to", ["z"]), ("dead_target", "skip"), ("protected", "security")):
        assert ledger.row_digest({**row, field: value}) != digest, field
    assert len(digest) == 64


def test_a_proof_with_a_wrong_commit_or_a_wrong_subject_file_is_refused(store):
    row = covered_row(store)
    row["proof"]["commit"] = "ab" * 20
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert "the proof commit is not a commit of the repository" in texts(problems, "R001")
    row = covered_row(store)
    row["proof"]["blobs"]["subject"] = {"path": "tests/test_shape.py",
                                        "blob": blob(store.repo, store.base_tree, "tests/test_shape.py")}
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert ("the subject blob names a different file than the file of the test in the baseline"
            in texts(problems, "R001"))
    row = covered_row(store)
    del row["proof"]["blobs"]["keeper"]
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert "the proof needs the keeper blob" in texts(problems, "R001")


@pytest.mark.parametrize("case", ["absent", "changed", "link", "folder-link", "folder", "other-name", "outside"])
def test_a_proof_patch_file_that_is_not_the_recorded_regular_file_is_refused(tmp_path, case):
    ledger_dir = tmp_path / "run"
    proofs = ledger_dir / "proofs"
    proofs.mkdir(parents=True)
    data = b"--- a/x\n+++ b/x\n"
    real = tmp_path / "real.patch"
    real.write_bytes(data)
    proof = {"patch": "proofs/R001.patch", "patch_sha": hashlib.sha256(data).hexdigest()}
    target = proofs / "R001.patch"
    if case == "changed":
        target.write_bytes(data + b"+more\n")
    elif case == "link":
        _link_or_skip(target, real)
    elif case == "folder-link":
        shutil.rmtree(proofs)
        (tmp_path / "elsewhere").mkdir()
        (tmp_path / "elsewhere" / "R001.patch").write_bytes(data)
        _link_or_skip(proofs, tmp_path / "elsewhere")
    elif case == "folder":
        target.mkdir()
    elif case == "other-name":
        (proofs / "R002.patch").write_bytes(data)
        proof["patch"] = "proofs/R002.patch"
    elif case == "outside":
        proof["patch"] = "../real.patch"
    expected = {"absent": "the proof patch file is missing",
                "changed": "the proof patch file does not match patch_sha",
                "link": "the proof patch file or its folder is a link",
                "folder-link": "the proof patch file or its folder is a link",
                "folder": "the proof patch is not a regular file",
                "other-name": "the proof patch must be proofs/R001.patch",
                "outside": "the proof patch must be proofs/R001.patch"}[case]
    assert ledger_proofs.patch_problem(ledger_dir, "R001", proof) == expected
    if case in ("absent", "changed"):
        target.write_bytes(data)
        assert ledger_proofs.patch_problem(ledger_dir, "R001", proof) is None


@pytest.mark.skipif(os.name != "nt", reason="a junction is a Windows folder link")
def test_a_windows_junction_is_a_link_for_the_reader_and_the_writer(tmp_path):
    import _winapi

    anchor = tmp_path / "top"
    anchor.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        _winapi.CreateJunction(str(outside), str(anchor / "docs"))
    except OSError:
        skip_or_fail_in_ci("this system cannot make a junction")
    assert ledger.is_link(anchor / "docs")
    with pytest.raises(ledger.LinkError):
        ledger.save_ledger(anchor, ("docs", "ledger.json"), {"rows": []})
    (outside / "ledger.json").write_bytes(b"{}")
    with pytest.raises(ledger.LinkError):
        ledger.open_no_link(anchor, ("docs", "ledger.json"))
    assert list(outside.iterdir()) == [outside / "ledger.json"]


def test_a_proof_patch_that_holds_the_home_path_is_refused(tmp_path):
    ledger_dir = tmp_path / "run"
    (ledger_dir / "proofs").mkdir(parents=True)
    data = b"--- /home/zed9/src/x.py\n+++ b/x\n"
    (ledger_dir / "proofs" / "R001.patch").write_bytes(data)
    proof = {"patch": "proofs/R001.patch", "patch_sha": hashlib.sha256(data).hexdigest()}
    assert ledger_proofs.patch_problem(ledger_dir, "R001", proof) == (
        "the proof patch file holds a private value of this machine")


# --------------------------------------------------------------------------- privacy


def test_the_login_as_a_plain_word_is_not_a_private_value():
    assert privacy.private_hits("the runner of the gate", Machine(host="", login="runner", home="/home/runner")) == []
    assert privacy.private_hits("RUNNER runs", Machine(host="", login="runner", home="/x")) == []


def test_the_login_in_a_path_or_before_an_at_sign_is_a_private_value():
    assert privacy.private_hits("see /work/runner/a", Machine(host="", login="runner", home="/x")) == ["runner"]
    assert privacy.private_hits("see C:\\runner", Machine(host="", login="runner", home="/x")) == ["runner"]
    assert privacy.private_hits("mail runner@box", Machine(host="", login="runner", home="/x")) == ["runner"]
    assert privacy.private_hits("/runners and xrunner@", Machine(host="", login="runner", home="/x")) == []


def test_machine_values_gives_the_three_values():
    values = _REAL_MACHINE_VALUES()
    assert isinstance(values, Machine)
    assert all(isinstance(v, str) for v in (values.host, values.login, values.home))


@pytest.mark.parametrize("home", ["/", "C:\\", "C:/", "\\"])
def test_a_home_that_is_a_file_system_root_is_not_a_private_value(home):
    assert privacy.private_hits("see /usr/x and C:\\x", Machine(host="", login="", home=home)) == []


def test_print_problems_redacts_each_private_value_in_each_line(capsys):
    problems = [ledger.Problem("R001", "the test /home/zed9/t.py::x is not in the baseline"),
                ledger.Problem(None, "the field scope came from box7 and zed9@box7.example")]
    ledger.print_problems(problems)
    err = capsys.readouterr().err
    assert "zed9" not in err and "box7" not in err
    assert err.splitlines() == [
        "jacked tests: R001: the test (private value)/t.py::x is not in the baseline",
        "jacked tests: the field scope came from (private value) and (private value)@(private value)"]


def test_a_ledger_value_that_holds_the_home_path_is_refused(tmp_path):
    rows = [make_row("R001", SUBJECT, mark="retain", kind=None, detects="see /home/zed9/notes")]
    problems = ledger_rows.static_problems(make_ledger(None, rows, scope="box7 only"), tmp_path)
    assert "the field detects holds a private value of this machine" in texts(problems, "R001")
    assert "the field scope holds a private value of this machine" in texts(problems, None)
    assert not any("/home/zed9" in t or "box7" in t for t in texts(problems))


def test_a_ledger_word_named_like_the_host_is_not_a_private_value(monkeypatch):
    monkeypatch.setattr(privacy, "machine_values", lambda: Machine(host="local.lan", login="", home="/home/q"))
    rows = [make_row("R001", SUBJECT, mark="tier", kind=None, tier_runner="local", tier_cadence="daily")]
    assert ledger_rows.static_problems(make_ledger(None, rows), Path("/x")) == []


# --------------------------------------------------------------------------- load and save


def test_save_and_load_give_the_same_ledger_and_lf_endings(tmp_path):
    data = make_ledger(None, [make_row("R001", "tests/a.py::t[\u00e9\udcff]", keeper=KEEPER)])
    path = tmp_path / "run" / "ledger.json"
    ledger.save_ledger(tmp_path, ("run", "ledger.json"), data)
    raw = path.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    assert ledger.load_ledger(path) == data
    assert list(json.loads(raw)) == sorted(json.loads(raw))
    ledger.save_ledger(tmp_path, ("run", "ledger.json"), data)
    assert path.read_bytes() == raw
    assert sorted(p.name for p in path.parent.iterdir()) == ["ledger.json"]


def test_load_refuses_a_link_a_duplicate_key_and_a_value_that_is_not_an_object(tmp_path):
    path = tmp_path / "ledger.json"
    for text in (b'{"rows": [], "rows": []}', b"[1]", b"{bad", b'{"version": NaN}'):
        path.write_bytes(text)
        with pytest.raises(ledger.LedgerError):
            ledger.load_ledger(path)
    real = tmp_path / "real.json"
    real.write_bytes(b"{}")
    link = tmp_path / "link.json"
    _link_or_skip(link, real)
    with pytest.raises(ledger.LedgerError):
        ledger.load_ledger(link)
    with pytest.raises(ledger.LinkError):
        ledger.save_ledger(tmp_path, ("link.json",), {"rows": []})
    assert real.read_bytes() == b"{}"
    assert link.is_symlink()


def test_save_refuses_a_linked_folder_below_the_anchor_and_writes_nothing_outside(tmp_path):
    anchor = tmp_path / "top"
    (anchor / "docs").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    _link_or_skip(anchor / "docs" / "linked", outside)
    with pytest.raises(ledger.LinkError):
        ledger.save_ledger(anchor, ("docs", "linked", "run", "ledger.json"), {"rows": []})
    assert list(outside.iterdir()) == []
    assert sorted(p.name for p in (anchor / "docs").iterdir()) == ["linked"]


def test_save_accepts_a_linked_folder_above_the_anchor(tmp_path):
    real = tmp_path / "real"
    (real / "top").mkdir(parents=True)
    _link_or_skip(tmp_path / "alias", real)
    ledger.save_ledger(tmp_path / "alias" / "top", ("docs", "ledger.json"), {"rows": []})
    assert json.loads((real / "top" / "docs" / "ledger.json").read_bytes()) == {"rows": []}


@pytest.mark.parametrize("parts", [(), ("..", "ledger.json"), ("a/b", "ledger.json"), ("a\\b",), (".",), ("",)])
def test_save_refuses_a_part_that_is_not_one_plain_name(tmp_path, parts):
    with pytest.raises(ledger.LinkError):
        ledger.save_ledger(tmp_path / "top", parts, {"rows": []})
    assert not (tmp_path / "ledger.json").exists() and not (tmp_path / "top").exists()


def test_save_checks_the_links_again_before_the_rename(tmp_path, monkeypatch):
    anchor = tmp_path / "top"
    (anchor / "docs").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    real_write = ledger.atomic_write_bytes

    def swap_then_write(path, data, **kwargs):
        def swap_then_check():
            (anchor / "docs").rename(tmp_path / "moved")
            _link_or_skip(anchor / "docs", outside)
            kwargs["before_replace"]()
        return real_write(path, data, **{**kwargs, "before_replace": swap_then_check})

    monkeypatch.setattr(ledger, "atomic_write_bytes", swap_then_write)
    with pytest.raises(ledger.LinkError):
        ledger.save_ledger(anchor, ("docs", "ledger.json"), {"rows": []})
    assert list(outside.iterdir()) == []
    assert not (tmp_path / "moved" / "ledger.json").exists()
