"""Tests moved from test_testdiet_ledger.py, as they were.

The sections: protected and proposed; the baseline; the states of the baseline; fix round 2; fix round 3; fix
round 4.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import ledger, ledger_rows, tree, treefiles
from jacked.testdiet.model import VERDICTS
from tests._testdiet import git

from tests.unit import test_testdiet_ledger as _base
from tests.unit.test_testdiet_ledger import (
    KEEPER,
    NO_EVIDENCE,
    OLD,
    RUN_FOLDER,
    SUBJECT,
    World,
    _link_or_skip,
    _speed_chain,
    _write_ledger,
    blob,
    cases,
    commit_all,
    commit_evidence,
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


# --------------------------------------------------------------------------- protected and proposed


def test_a_protected_proposed_delete_row_is_ready(store):
    row = covered_row(store, status="proposed", protected="security")
    assert ledger.verify_ledger(make_ledger(store, [row]), store.place) == []


@pytest.mark.parametrize("status", ["planned", "applied"])
def test_a_protected_delete_row_that_is_planned_or_applied_is_refused(store, status):
    row = covered_row(store, status=status, protected="security")
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert "a protected delete row must have the status proposed" in texts(problems, "R001")


def test_a_protected_speed_row_can_be_planned(store):
    row = make_row("R001", SUBJECT, mark="speed", kind=None, protected="security")
    problems = ledger_rows.static_problems(make_ledger(store, [row]), store.top)
    assert problems == []


def test_a_proposed_row_with_a_batch_or_with_no_proof_is_refused(store):
    row = covered_row(store, status="proposed", batch=1)
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert "a proposed row has no batch" in texts(problems, "R001")
    bare = make_row("R002", SUBJECT, keeper=KEEPER, status="proposed")
    problems = ledger.verify_ledger(make_ledger(store, [bare]), store.place)
    assert "the row needs a proof by the method defect" in texts(problems, "R002")
    tier = make_row("R003", SUBJECT, mark="tier", kind=None, status="proposed", tier_runner="a", tier_cadence="b")
    problems = ledger.verify_ledger(make_ledger(store, [tier]), store.place)
    assert ("only a delete or a consolidate row, or a row that renames a protected test, can be proposed"
            in texts(problems, "R003"))


# --------------------------------------------------------------------------- the baseline


def test_a_ready_covered_delete_row_passes(store):
    assert ledger.verify_ledger(make_ledger(store, [covered_row(store)]), store.place) == []


def _refuses_each_cut(world: World, run_id: str, fragment: str, **fields) -> None:
    """The writer of the evidence refuses a baseline that does not prove the base tree, so verify refuses each cut.

    The rule of the store (``record.proves`` and ``seen_answer``) runs when ``ids`` or ``ledger baseline`` writes
    the evidence. With no evidence in HEAD, verify gives its line and the line of each row that needs it.
    """
    rows = [covered_row(world), prove(world, make_row("R002", "tests/test_shape.py::test_shape_one", mark="speed",
                                                       kind=None), subject="failed", after="failed")]
    value = make_ledger(world, rows, baseline_run=run_id, **fields)
    line = commit_evidence(world, dict(value))
    assert line is not None and "the baseline run proves no base tree" in line and fragment in line, line
    assert line.endswith(", so the baseline evidence cannot be written"), line
    problems = ledger.verify_ledger(value, world.place)
    assert NO_EVIDENCE in texts(problems, None)  # a base_tree of another tree gives the line of the HEAD link too
    assert "a delete row needs a baseline that proves the base tree" in texts(problems, "R001")
    assert "a speed row needs a baseline that proves the base tree" in texts(problems, "R002")


def test_a_ledger_with_a_delete_row_and_no_baseline_is_refused(store):
    problems = ledger.verify_ledger(make_ledger(store, [covered_row(store)], baseline_run=None), store.place)
    assert "the ledger names no baseline run" in texts(problems, None)
    assert "a delete row needs a baseline that proves the base tree" in texts(problems, "R001")
    value = make_ledger(store, [covered_row(store)], baseline_run="20261126T090000000000Z-00000000")
    assert commit_evidence(store, dict(value)) == ("the baseline run is not in the history of this clone, so the "
                                                   "baseline evidence cannot be written")
    assert texts(ledger.verify_ledger(value, store.place), None) == [NO_EVIDENCE]


def test_a_baseline_of_a_different_tree_is_refused(store):
    other_tree = git(store.repo, "rev-parse", "HEAD~1^{tree}")
    _refuses_each_cut(store, store.baseline, "different tree", base_tree=other_tree)


def test_a_baseline_of_a_different_gate_command_is_refused(store):
    _refuses_each_cut(store, store.baseline, "gate command", gate_command_sha="f0" * 32)


@pytest.mark.parametrize("verdict", [v for v in VERDICTS if v != "passed"])
def test_a_baseline_with_each_verdict_but_passed_refuses_each_cut(store, verdict):
    shape = {"failed": dict(exit_code=1), "conflict": dict(tests=cases({SUBJECT: "failed"})),
             "no-data": dict(tests=[]), "unknown": dict(exit_code=None)}[verdict]
    run_id = record(store, "20261126T100000", **shape)
    _refuses_each_cut(store, run_id, "verdict")


@pytest.mark.parametrize("tree_changed", [True, None])
def test_a_baseline_whose_tree_changed_or_is_unknown_refuses_each_cut(store, tree_changed):
    run_id = record(store, "20261126T100000", tree_changed=tree_changed)
    _refuses_each_cut(store, run_id, "changed the tree" if tree_changed else "not known")


@pytest.mark.parametrize("schema", [None, 2])
def test_a_baseline_with_no_schema_or_a_different_schema_refuses_each_cut(store, schema):
    _refuses_each_cut(store, record(store, "20261126T100000", schema=schema), "record format")


def test_a_baseline_with_a_newer_failed_run_of_the_same_identity_refuses_each_cut(store):
    record(store, "20261126T110000", exit_code=1)
    _refuses_each_cut(store, store.baseline, "newest run")


def test_a_newer_green_run_of_the_same_identity_keeps_the_baseline(store):
    record(store, "20261126T110000")
    assert ledger.verify_ledger(make_ledger(store, [covered_row(store)]), store.place) == []


def test_a_baseline_that_was_not_wrapped_refuses_each_cut(store):
    run_id = record(store, "20261126T100000", source="record", machine_id=None, folder=None)
    _refuses_each_cut(store, run_id, "jacked tests record")


def test_a_baseline_of_a_tree_with_changes_is_refused(store):
    _refuses_each_cut(store, record(store, "20261126T100000", clean=False), "not committed")


def test_a_baseline_that_the_user_stopped_or_whose_inputs_changed_refuses_each_cut(store):
    _refuses_each_cut(store, record(store, "20261126T100000", interrupted=True), "stopped")
    _refuses_each_cut(store, record(store, "20261126T100001", inputs_sha="ab" * 32, inputs_changed=True),
                      "--input")


def test_a_ledger_with_only_retain_and_tier_rows_needs_no_baseline(store):
    rows = [make_row("R001", SUBJECT, mark="retain", kind=None),
            make_row("R002", KEEPER, mark="tier", kind=None, tier_runner="nightly", tier_cadence="daily")]
    assert ledger.verify_ledger(make_ledger(store, rows, baseline_run=None), store.place) == []


# --------------------------------------------------------------------------- the states of the baseline


def test_a_delete_row_for_a_test_that_fails_in_the_baseline_is_refused(store):
    flaky = prove(store, make_row("R001", "tests/test_calc.py::test_flaky", keeper=KEEPER),
                  subject="failed", keeper="failed")
    problems = ledger.verify_ledger(make_ledger(store, [flaky]), store.place)
    assert ("the test tests/test_calc.py::test_flaky is flaky in the baseline; a cut needs a test that passed"
            in texts(problems, "R001"))
    run_id = record(store, "20261126T100000", tests=cases({SUBJECT: "failed"}))
    problems = ledger.verify_ledger(make_ledger(store, [covered_row(store)], baseline_run=run_id), store.place)
    assert texts(problems, "R001")


def test_a_delete_row_for_a_test_that_is_not_in_the_baseline_is_refused(store):
    row = prove(store, make_row("R001", "tests/test_calc.py::test_gone", keeper=KEEPER), subject="failed",
                keeper="failed", blobs={"subject": {"path": "tests/test_calc.py",
                                                    "blob": blob(store.repo, store.base_tree, "tests/test_calc.py")},
                                        "keeper": {"path": "tests/test_keep.py",
                                                   "blob": blob(store.repo, store.base_tree, "tests/test_keep.py")}})
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert "the test tests/test_calc.py::test_gone is not in the baseline" in texts(problems, "R001")


def test_a_keeper_that_is_skipped_or_absent_in_the_baseline_is_refused(store):
    for keeper, state in (("tests/test_keep.py::test_skipped_keeper", "skipped"),
                          ("tests/test_keep.py::test_absent", "not in the baseline")):
        row = prove(store, make_row("R001", SUBJECT, keeper=keeper), subject="failed", keeper="failed")
        problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
        assert f"the keeper {keeper} is {state}; a keeper must pass in the baseline" in texts(problems, "R001")


def test_a_skipped_test_in_a_row_of_a_different_kind_is_refused(store):
    row = prove(store, make_row("R001", OLD, kind="shape"), subject="passed")
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert f"the test {OLD} is skipped in the baseline; a cut needs a test that passed" in texts(problems, "R001")


# --------------------------------------------------------------------------- fix round 2


def test_an_unknown_field_of_an_area_a_failing_set_a_blob_or_the_commits_is_refused(store):
    areas = {"calc": {"files": ["tests/test_calc.py"], "state": "open", "owner": "x"}}
    sets = [{"signature": "ab" * 32, "tests": [SUBJECT], "base": "failed", "verdict": "known-failure",
             "row": None, "note": "y"}]
    problems = ledger_rows.static_problems(make_ledger(store, [], areas=areas, failing_sets=sets), store.top)
    assert "the field owner is not a field of an area" in texts(problems, None)
    assert "the field note is not a field of a failing set" in texts(problems, None)
    row = covered_row(store)
    row["proof"]["blobs"]["subject"]["mode"] = "100644"
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert texts(problems, "R001") == ["the field mode is not a field of a blob entry"]
    data, _, _, _, _ = _speed_chain(store)
    data["rows"][0]["proof"]["commits"]["scratch"] = store.base_commit
    problems = ledger.verify_ledger(data, store.place)
    assert texts(problems, "R001") == ["the field scratch is not a field of the commits of a proof"]


@pytest.mark.parametrize("item, fragment", [
    ({"signature": "not a sha"}, "the signature of a failing set is not a SHA-256"),
    ({"tests": []}, "the tests of a failing set are not a list of test IDs"),
    ({"tests": [" "]}, "the tests of a failing set are not a list of test IDs"),
    ({"tests": "x"}, "the tests of a failing set are not a list of test IDs"),
])
def test_the_signature_and_the_tests_of_a_failing_set_are_checked(item, fragment):
    base = {"signature": "ab" * 32, "tests": [SUBJECT], "base": "failed", "verdict": "known-failure", "row": None}
    problems = ledger_rows.static_problems(make_ledger(None, [], failing_sets=[{**base, **item}]), Path("/x"))
    assert texts(problems, None) == [fragment]


def test_the_evidence_writer_reads_the_store_one_time_and_verify_reads_no_store(store, capsys):
    runs = store.store / "runs"
    # Newer than the baseline, so each read of the store (newest first) gets to it before the baseline.
    (runs / "20261127T000000000000Z-0a0b0c0d.meta.json").write_bytes(b"{damaged")
    data = make_ledger(store, [covered_row(store), dead_row(store)])  # the writer of ids and ledger baseline
    warnings = [line for line in capsys.readouterr().err.splitlines() if "damaged record" in line]
    assert len(warnings) == 1
    # verify of a ledger of a run folder reads the committed evidence, so it needs no store at all.
    shutil.rmtree(store.store)
    assert ledger.verify_ledger(data, store.place) == []
    assert capsys.readouterr().err == ""


def test_verify_reads_the_ledger_at_the_checked_path(repo, monkeypatch):
    monkeypatch.chdir(repo.top)
    _write_ledger(repo, make_ledger(repo, [covered_row(repo)]))
    commit_all(repo.top, "the ledger")  # R4-6: verify reads the ledger of HEAD
    elsewhere = repo.top.parent / "elsewhere"
    (elsewhere / "inner").mkdir(parents=True)
    (elsewhere / "2026-11-27-trim").mkdir()
    (elsewhere / "2026-11-27-trim" / "ledger.json").write_bytes(b"{not json")
    _link_or_skip(repo.top / "docs" / "test-diet" / "link", elsewhere / "inner")
    path = "docs/test-diet/link/../2026-11-27-trim/ledger.json"
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", path], catch_exceptions=False)
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."]


def test_a_link_below_the_common_git_directory_is_refused(repo):
    common = tree.common_dir(repo.top)
    (common / "jacked-test-diet").mkdir()
    outside = repo.top.parent / "outside"
    (outside / "run").mkdir(parents=True)
    _link_or_skip(common / "jacked-test-diet" / "linked", outside)
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=common / "jacked-test-diet" / "linked" / "run",
                               top=repo.top)
    with pytest.raises(ledger.LinkError):
        ledger.run_folder(place)
    plain = ledger.LedgerPlace(store=repo.store, ledger_dir=common / "jacked-test-diet", top=repo.top)
    assert ledger.run_folder(plain) is None


# --------------------------------------------------------------------------- fix round 3


def test_a_line_that_says_the_ledger_cannot_be_read_is_redacted(repo, monkeypatch):
    def refuse(cwd):
        raise tree.GitRefused("git refuses this repository (fatal: detected dubious ownership in repository at "
                              "'/home/zed9/repo')")

    monkeypatch.chdir(repo.top)
    monkeypatch.setattr(tree, "work_tree_top", refuse)
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", "ledger.json"], catch_exceptions=False)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "jacked tests: the ledger cannot be read: GitRefused: git refuses this repository (fatal: detected dubious "
        "ownership in repository at '(private value)/repo')"]


def test_a_missing_batch_tree_in_a_chain_proof_does_not_stop_the_other_checks(repo):
    data, _, _, _, _ = _speed_chain(repo)
    data["batches"]["1"]["after"] = "ab" * 20
    data["rows"].append(covered_row(repo, key="R002"))
    del data["rows"][1]["proof"]["blobs"]["keeper"]
    problems = ledger.verify_ledger(data, repo.place)
    assert (f"the after tree of batch 1 or the after commit of the proof {treefiles.NOT_IN_CLONE}"
            in texts(problems, "R001"))
    assert "the proof needs the keeper blob" in texts(problems, "R002")
    assert not any("a check of the ledger stopped" in t for t in texts(problems, None))


def test_the_commits_and_the_blob_entries_of_every_proof_refuse_an_unknown_key(store):
    retain = make_row("R001", SUBJECT, mark="retain", kind=None,
                      proof={"method": "defect", "commits": {"scratch": store.base_commit},
                             "blobs": {"subject": {"path": "tests/test_calc.py", "blob": "ab" * 20, "mode": "x"}}})
    proposed = prove(store, make_row("R002", KEEPER, mark="consolidate", kind="shape", status="proposed",
                                     renamed_to=["tests/test_keep.py::test_adds_all"]), subject="passed")
    proposed["proof"]["commits"] = {"scratch": store.base_commit}
    problems = ledger.verify_ledger(make_ledger(store, [retain, proposed]), store.place)
    assert "the field scratch is not a field of the commits of a proof" in texts(problems, "R001")
    assert "the field mode is not a field of a blob entry" in texts(problems, "R001")
    assert texts(problems, "R002") == ["the field scratch is not a field of the commits of a proof"]


def test_a_link_to_the_top_on_the_way_to_the_ledger_is_refused(repo):
    _link_or_skip(repo.top / "a", repo.top)
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=repo.top / "a" / RUN_FOLDER, top=repo.top)
    with pytest.raises(ledger.LinkError):
        ledger.run_folder(place)


def test_a_link_to_the_git_directory_inside_the_work_tree_is_refused(repo):
    _link_or_skip(repo.top / "docs" / "test-diet" / "y", tree.common_dir(repo.top))
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=repo.top / "docs" / "test-diet" / "y", top=repo.top)
    with pytest.raises(ledger.LinkError):
        ledger.run_folder(place)


def test_a_link_that_is_the_way_to_the_top_from_above_it_is_allowed(repo, tmp_path):
    _link_or_skip(tmp_path / "clone-alias", repo.top)
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=tmp_path / "clone-alias" / RUN_FOLDER, top=repo.top)
    assert ledger.run_folder(place) == RUN_FOLDER


# --------------------------------------------------------------------------- fix round 4


def test_a_link_to_the_top_below_an_allowed_alias_is_refused(repo, tmp_path):
    _link_or_skip(tmp_path / "alias", repo.top)
    _link_or_skip(repo.top / "a", repo.top)
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=tmp_path / "alias" / "a" / RUN_FOLDER, top=repo.top)
    with pytest.raises(ledger.LinkError):
        ledger.run_folder(place)


def test_a_link_to_the_git_directory_below_an_allowed_alias_is_refused(repo, tmp_path):
    _link_or_skip(tmp_path / "alias", repo.top)
    _link_or_skip(repo.top / "docs" / "test-diet" / "y", tree.common_dir(repo.top))
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=tmp_path / "alias" / "docs" / "test-diet" / "y",
                               top=repo.top)
    with pytest.raises(ledger.LinkError):
        ledger.run_folder(place)


def test_an_unknown_blob_name_is_refused_on_every_proof(store):
    scratch = {"path": "tests/test_calc.py", "blob": "ab" * 20}
    retain = make_row("R001", SUBJECT, mark="retain", kind=None,
                      proof={"method": "defect", "blobs": {"scratch": scratch}})
    wrong_method = covered_row(store, key="R002")
    wrong_method["proof"]["method"] = "unskip"
    wrong_method["proof"]["blobs"]["scratch"] = scratch
    line = "the proof blob scratch is not subject, keeper or after"
    problems = ledger.verify_ledger(make_ledger(store, [retain, wrong_method]), store.place)
    assert texts(problems, "R001").count(line) == 1
    assert texts(problems, "R002").count(line) == 1
    assert line in texts(ledger_rows.static_problems(make_ledger(None, [retain]), Path("/x")), "R001")


def _time_out(*args, **kwargs):
    raise tree.GitTimeout("git did not answer in 30 seconds")


STOPPED = ("a check of the ledger stopped (GitTimeout: git did not answer in 30 seconds), so the ledger is "
           "not ready")


def test_a_git_time_out_in_a_link_of_the_chain_is_a_stopped_check(repo, monkeypatch):
    data, _, _, _, _ = _speed_chain(repo)
    monkeypatch.setattr(tree, "changed_paths", _time_out)
    problems = ledger.verify_ledger(data, repo.place)
    assert STOPPED in texts(problems, None)
    assert not any(treefiles.NOT_IN_CLONE in t for t in texts(problems))


def test_a_git_time_out_in_a_chain_proof_is_a_stopped_check(repo, monkeypatch):
    data, _, _, _, _ = _speed_chain(repo)
    monkeypatch.setattr(ledger, "outside_paths", lambda *args: [])
    monkeypatch.setattr(tree, "changed_paths", _time_out)
    problems = ledger.verify_ledger(data, repo.place)
    assert STOPPED in texts(problems, None)
    assert not any(treefiles.NOT_IN_CLONE in t for t in texts(problems))


def test_outside_paths_tells_a_missing_tree_from_a_git_failure(repo, monkeypatch):
    # A missing tree on either side, or on both, is the same answer: the diff fails, then rev-parse finds no object.
    for pair in ((repo.base_tree, "ab" * 20), ("ab" * 20, repo.base_tree), ("ab" * 20, "ab" * 20)):
        with pytest.raises(ledger.MissingObject):
            ledger.outside_paths(repo.top, RUN_FOLDER, *pair)
    assert not issubclass(tree.GitTimeout, ledger.MissingObject)
    monkeypatch.setattr(tree, "changed_paths", _time_out)
    with pytest.raises(tree.GitTimeout):
        ledger.outside_paths(repo.top, RUN_FOLDER, repo.base_tree, repo.base_tree)

    def failed_diff(*args, **kwargs):
        raise tree.TreeError("git diff-tree exited with 128")

    # The diff runs first; a failed diff of two trees that exist is the git failure, not a missing tree.
    monkeypatch.setattr(tree, "changed_paths", failed_diff)
    with pytest.raises(tree.TreeError) as raised:
        ledger.outside_paths(repo.top, RUN_FOLDER, repo.base_tree, repo.base_tree)
    assert not isinstance(raised.value, ledger.MissingObject)
