"""Tests moved from test_testdiet_ledger.py, as they were.

The sections: the run folder and the chain; the command.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import ledger, tree, treefiles

from tests.unit import test_testdiet_ledger as _base
from tests.unit.test_testdiet_ledger import (
    FILES,
    KEEPER,
    OLD,
    RUN_FOLDER,
    SUBJECT,
    World,
    _entry,
    _ledger_commit,
    _link_or_skip,
    _speed_chain,
    _write,
    _write_ledger,
    blob,
    commit_all,
    covered_row,
    make_ledger,
    make_row,
    prove,
    texts,
    with_history,
)

#: The fixtures of test_testdiet_ledger.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
repo = _base.repo
world = _base.world


# --------------------------------------------------------------------------- the run folder and the chain


def test_the_run_folder_is_the_folder_of_the_ledger_in_the_work_tree(repo):
    assert ledger.run_folder(repo.place) == RUN_FOLDER
    common = tree.common_dir(repo.top)
    (common / "jacked-test-diet" / "x").mkdir(parents=True)
    inside_git = ledger.LedgerPlace(store=repo.store, ledger_dir=common / "jacked-test-diet" / "x", top=repo.top)
    assert ledger.run_folder(inside_git) is None
    (repo.top.parent / "elsewhere").mkdir()
    beside = ledger.LedgerPlace(store=repo.store, ledger_dir=repo.top.parent / "elsewhere", top=repo.top)
    assert ledger.run_folder(beside) is None
    unborn = ledger.LedgerPlace(store=repo.store, ledger_dir=repo.ledger_dir / "not" / "made", top=repo.top)
    assert ledger.run_folder(unborn) == f"{RUN_FOLDER}/not/made"


def test_a_link_inside_the_work_tree_on_the_way_to_the_ledger_is_refused(repo):
    real = repo.top / "real"
    real.mkdir()
    _link_or_skip(repo.top / "docs" / "linked", real)
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=repo.top / "docs" / "linked", top=repo.top)
    with pytest.raises(ledger.LedgerError):
        ledger.run_folder(place)
    problems = ledger.verify_ledger(make_ledger(repo, []), place)
    assert any("link" in t for t in texts(problems, None))


def test_the_cli_verify_of_a_report_ledger_says_that_it_is_not_a_gate(repo, monkeypatch):
    # The lead's condition on reading 5 of round 4: a ledger outside the work tree (the report mode, in the common git
    # directory) is in no commit and gets no HEAD tie, so its output must not be a ready verdict for a pull request.
    folder = Path(tree.common_dir(repo.top)) / "jacked-test-diet" / "2026-11-28-trim"
    folder.mkdir(parents=True)
    (folder / "ledger.json").write_text(json.dumps(make_ledger(repo, [])), encoding="utf-8")
    monkeypatch.chdir(repo.top)
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", str(folder / "ledger.json")], catch_exceptions=False)
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == [
        "jacked tests: the ledger is a report outside the work tree, not a gate: it gives no ready verdict for a pull "
        "request. Its 0 rows pass the checks of a report."], result.stderr


def test_the_cli_verify_of_a_ledger_in_a_linked_folder_gives_the_link_line_once(repo, monkeypatch):
    # The advisor's check of 1bb1b2bf: verify now reads the run folder before verify_ledger. A linked folder must
    # still give the link line of verify_ledger ("the ledger cannot be checked: ..."), one time, with no traceback.
    real = repo.top / "real"
    real.mkdir()
    (real / "ledger.json").write_text(json.dumps(make_ledger(repo, [])), encoding="utf-8")
    _link_or_skip(repo.top / "docs" / "linked", real)
    monkeypatch.chdir(repo.top)
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", "docs/linked/ledger.json"], catch_exceptions=False)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "jacked tests: the ledger cannot be checked: a folder on the way from the top of the work tree or the git "
        "directory to the ledger is a link"], result.stderr


@pytest.mark.parametrize("folder", [".", "tests/unit", "docs/test-diet", "docs/test-diet/a/b", "docs/other/a"])
def test_a_ledger_in_a_folder_that_is_not_a_run_folder_is_refused(repo, folder):
    ledger_dir = repo.top / folder
    ledger_dir.mkdir(parents=True, exist_ok=True)
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=ledger_dir, top=repo.top)
    problems = ledger.verify_ledger(make_ledger(repo, []), place)
    assert any("must be in a run folder docs/test-diet/<name>" in t for t in texts(problems, None))


def test_a_ledger_in_tests_cannot_hide_a_test_edit_in_the_chain(repo):
    (repo.top / "tests" / "unit").mkdir(parents=True)
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=repo.top / "tests" / "unit", top=repo.top)
    _write(repo.repo, {"tests/unit/ledger.json": b"{}\n", "tests/unit/test_x.py": b"def test_x():\n    pass\n"})
    _, before = commit_all(repo.repo, "ledger and a test in tests/unit")
    problems = ledger.verify_ledger(make_ledger(repo, [_tier(1)], batches={"1": _entry(before, before)}), place)
    assert ("the before tree of batch 1 differs from base_tree outside the run files: 2 paths, such as "
            "tests/unit/ledger.json") in texts(problems, None)
    # A folder that is not a run folder has no run file (verify reads the paths through outside_paths).
    assert ledger.outside_paths(repo.top, None, repo.base_tree, before) == ["tests/unit/ledger.json",
                                                                           "tests/unit/test_x.py"]


def _tier(batch: int, key: str = "R001", status: str = "applied") -> dict:
    return make_row(key, SUBJECT, mark="tier", kind=None, batch=batch, status=status,
                    tier_runner="nightly job", tier_cadence="each night")


def test_a_batch_1_before_that_differs_from_base_tree_only_in_the_run_folder_passes(repo):
    _, before = _ledger_commit(repo)
    _write(repo.repo, {"tests/test_shape.py": b"def test_shape_one():\n    assert 1\n"})
    _, after = commit_all(repo.repo, "batch 1")
    data = with_history(repo, make_ledger(repo, [_tier(1)], batches={"1": _entry(before, after)}))
    assert ledger.verify_ledger(data, repo.place) == []


def test_a_batch_1_before_that_differs_outside_the_run_folder_is_refused(repo):
    _write(repo.repo, {f"{RUN_FOLDER}/ledger.json": b"{}\n", "src/calc.py": b"x = 2\n"})
    _, before = commit_all(repo.repo, "ledger and a change")
    _, after = commit_all(repo.repo, "batch 1")
    problems = ledger.verify_ledger(make_ledger(repo, [_tier(1)], batches={"1": _entry(before, after)}),
                                    repo.place)
    assert ("the before tree of batch 1 differs from base_tree outside the run files: 1 path, such as "
            "src/calc.py") in texts(problems, None)


def _two_batches(world: World, link_change: dict[str, bytes]) -> dict:
    _, before1 = _ledger_commit(world)
    _write(world.repo, {"tests/test_shape.py": b"def test_shape_one():\n    assert 1\n"})
    _, after1 = commit_all(world.repo, "batch 1")
    _write(world.repo, link_change)
    _, before2 = commit_all(world.repo, "between")
    _write(world.repo, {"tests/test_shape.py": b"def test_shape_one():\n    assert 2\n"})
    _, after2 = commit_all(world.repo, "batch 2")
    return make_ledger(world, [_tier(1), _tier(2, "R002")],
                       batches={"1": _entry(before1, after1), "2": _entry(before2, after2)})


def test_a_chain_link_that_differs_only_in_the_run_folder_passes(repo):
    data = with_history(repo, _two_batches(repo, {f"{RUN_FOLDER}/ledger.json": b'{"batches": 1}\n'}))
    assert ledger.verify_ledger(data, repo.place) == []


def test_a_chain_link_that_differs_outside_the_run_folder_is_refused(repo):
    data = _two_batches(repo, {"src/calc.py": b"x = 3\n"})
    problems = ledger.verify_ledger(data, repo.place)
    assert ("the before tree of batch 2 differs from the after tree of batch 1 outside the run files: 1 path, "
            "such as src/calc.py") in texts(problems, None)


def test_a_chain_link_that_differs_by_another_file_of_the_run_folder_is_refused(repo):
    _write(repo.repo, {f"{RUN_FOLDER}/ledger.json": b"{}\n", f"{RUN_FOLDER}/extra.py": b"x = 1\n"})
    _, before = commit_all(repo.repo, "ledger and an extra file")
    problems = ledger.verify_ledger(make_ledger(repo, [_tier(1)], batches={"1": _entry(before, before)}),
                                    repo.place)
    assert ("the before tree of batch 1 differs from base_tree outside the run files: 1 path, such as "
            f"{RUN_FOLDER}/extra.py") in texts(problems, None)


def test_a_chain_link_that_differs_only_by_the_three_run_files_passes(repo):
    _write(repo.repo, {f"{RUN_FOLDER}/ledger.json": b"{}\n", f"{RUN_FOLDER}/report.html": b"<p>r</p>\n",
                       f"{RUN_FOLDER}/proofs/R001.patch": b"--- a\n+++ b\n"})
    _, before = commit_all(repo.repo, "the three run files")
    assert ledger.outside_paths(repo.top, RUN_FOLDER, repo.base_tree, before) == []
    data = with_history(repo, make_ledger(repo, [_tier(1)], batches={"1": _entry(before, before)}))
    assert ledger.verify_ledger(data, repo.place) == []
    _write(repo.repo, {f"{RUN_FOLDER}/proofs/notes.patch": b"x\n", f"{RUN_FOLDER}/proofs/R1.patch": b"x\n"})
    _, after = commit_all(repo.repo, "two names that are not run files")
    assert ledger.outside_paths(repo.top, RUN_FOLDER, before, after) == [f"{RUN_FOLDER}/proofs/R1.patch",
                                                                        f"{RUN_FOLDER}/proofs/notes.patch"]


def test_a_path_whose_name_only_starts_with_the_run_folder_name_is_outside_it(repo):
    _write(repo.repo, {f"{RUN_FOLDER}x/ledger.json": b"{}\n", f"{RUN_FOLDER}/ledger.json": b"{}\n"})
    _, changed = commit_all(repo.repo, "two folders")
    assert ledger.outside_paths(repo.top, RUN_FOLDER, repo.base_tree, changed) == [f"{RUN_FOLDER}x/ledger.json"]


def test_a_tree_of_the_chain_that_git_cannot_find_is_refused(repo):
    # The line names both trees of the link (pinned: the reviewers found it unpinned).
    data = make_ledger(repo, [_tier(1)], batches={"1": _entry("ab" * 20, "cd" * 20)})
    problems = ledger.verify_ledger(data, repo.place)
    assert f"a tree of the chain (the before tree of batch 1 or base_tree) {treefiles.NOT_IN_CLONE}" in texts(
        problems, None)


def test_a_missing_tree_of_a_later_link_names_the_after_tree_of_the_batch_before_it(repo):
    data = make_ledger(repo, [_tier(1), _tier(2, "R002")],
                       batches={"1": _entry(repo.base_tree, repo.base_tree), "2": _entry("ab" * 20, "cd" * 20)})
    problems = ledger.verify_ledger(data, repo.place)
    assert (f"a tree of the chain (the before tree of batch 2 or the after tree of batch 1) {treefiles.NOT_IN_CLONE}"
            in texts(problems, None))


def test_an_applied_row_whose_batch_has_no_entry_is_refused(repo):
    problems = ledger.verify_ledger(make_ledger(repo, [_tier(1), _tier(None, "R002")]), repo.place)
    assert "the row is applied, but batch 1 has no entry" in texts(problems, "R001")
    assert "the row is applied, and it has no batch" in texts(problems, "R002")


def test_a_gap_in_the_batch_numbers_is_refused(repo):
    _, before = _ledger_commit(repo)
    entry = _entry(before, before)
    for batches in ({"1": entry, "3": entry}, {"2": entry}, {"01": entry}, {"1": "not an entry"}):
        problems = ledger.verify_ledger(make_ledger(repo, [], batches=batches), repo.place)
        assert any("batch" in t for t in texts(problems, None)), batches
    problems = ledger.verify_ledger(make_ledger(repo, [], batches={"1": entry, "3": entry}), repo.place)
    assert "the batch numbers have a gap: a ledger has batch 1 to N with no number left out" in texts(problems, None)


def test_a_ledger_outside_the_work_tree_with_a_batch_is_refused(repo):
    _, before = _ledger_commit(repo)
    outside = tree.common_dir(repo.top) / "jacked-test-diet" / "2026-11-27-trim"
    outside.mkdir(parents=True)
    place = ledger.LedgerPlace(store=repo.store, ledger_dir=outside, top=repo.top)
    problems = ledger.verify_ledger(make_ledger(repo, [_tier(1)], batches={"1": _entry(before, before)}), place)
    assert "the ledger is outside the work tree, so it can have no batch" in texts(problems, None)
    assert "the ledger is outside the work tree, so it can have no applied row" in texts(problems, "R001")
    assert ledger.verify_ledger(make_ledger(repo, [_tier(None, status="planned")]), place) == []


def test_a_proof_of_an_older_body_of_the_new_form_is_refused(repo):
    data, _, mid_blob, _, _ = _speed_chain(repo)
    assert ledger.verify_ledger(data, repo.place) == []
    data["rows"][0]["proof"]["blobs"]["after"]["blob"] = mid_blob
    problems = ledger.verify_ledger(data, repo.place)
    assert ("the after blob is not the body of tests/test_calc.py in the after tree of batch 1: the proof ran "
            "on an older body. Run the proof again.") in texts(problems, "R001")


def test_a_chain_proof_whose_commits_are_not_the_commits_of_its_batch_is_refused(repo):
    data, _, _, _, _ = _speed_chain(repo)
    commits = data["rows"][0]["proof"]["commits"]
    commits["subject"], commits["after"] = commits["after"], commits["subject"]
    problems = ledger.verify_ledger(data, repo.place)
    assert ("the proof commit after is not a commit of the chain: its tree differs from the after tree of batch 1 "
            "outside the run files") in texts(problems, "R001")
    assert ("the proof commit subject is not a commit of the chain: its tree differs from the before tree of "
            "batch 1 outside the run files") in texts(problems, "R001")


def test_a_proof_whose_subject_is_not_the_body_of_the_before_tree_is_refused(repo):
    data, _, mid_blob, _, _ = _speed_chain(repo)
    data["rows"][0]["proof"]["blobs"]["subject"]["blob"] = mid_blob
    problems = ledger.verify_ledger(data, repo.place)
    assert ("the subject blob is not the body of tests/test_calc.py in the before tree of batch 1: the proof "
            "ran on an older body. Run the proof again.") in texts(problems, "R001")


def test_a_proof_whose_keeper_file_changed_in_a_later_batch_is_refused(repo):
    _, before1 = _ledger_commit(repo)
    _write(repo.repo, {"tests/test_calc.py": FILES["tests/test_calc.py"].replace(
        b"def test_adds():\n    assert add(1, 2) == 3\n\n\n", b"")})
    _, after1 = commit_all(repo.repo, "batch 1: cut test_adds")
    row = make_row("R001", SUBJECT, kind="covered", keeper=KEEPER, batch=1, status="applied")
    prove(repo, row, subject="failed", keeper="failed",
          blobs={"subject": {"path": "tests/test_calc.py", "blob": blob(repo.repo, before1, "tests/test_calc.py")},
                 "keeper": {"path": "tests/test_keep.py", "blob": blob(repo.repo, after1, "tests/test_keep.py")}})
    batches = {"1": _entry(before1, after1)}
    assert ledger.verify_ledger(with_history(repo, make_ledger(repo, [row], batches=batches)), repo.place) == []
    _write(repo.repo, {"tests/test_keep.py": FILES["tests/test_keep.py"] + b"\n# changed\n"})
    _, after2 = commit_all(repo.repo, "batch 2: edit the keeper file")
    batches["2"] = _entry(after1, after2)
    rows = [row, _tier(2, "R002")]
    problems = ledger.verify_ledger(make_ledger(repo, rows, batches=batches), repo.place)
    assert ("the keeper blob is not the body of tests/test_keep.py in the final tree: the proof ran on an older "
            "body. Run the proof again.") in texts(problems, "R001")


# --------------------------------------------------------------------------- the command


def test_cli_ledger_verify_exits_1_and_prints_one_line_for_each_problem(repo, capsys, monkeypatch):
    monkeypatch.chdir(repo.top)
    rows = [make_row("R001", SUBJECT, keeper=KEEPER, detects=None, risk=""), make_row("R002", OLD, mark="trim")]
    data = make_ledger(repo, rows)
    expected = ledger.verify_ledger(data, repo.place)
    assert len(expected) >= 3
    path = _write_ledger(repo, data)
    commit_all(repo.top, "the ledger")  # R4-6: verify reads the ledger of HEAD
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", str(path)], catch_exceptions=False)
    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == len(expected)
    assert all(line.startswith("jacked tests: ") for line in result.stderr.splitlines())
    ledger.print_problems(expected)
    assert capsys.readouterr().err.splitlines() == result.stderr.splitlines()


def test_cli_ledger_verify_exits_0_on_a_ready_ledger_and_1_on_a_file_it_cannot_read(repo, monkeypatch):
    monkeypatch.chdir(repo.top)
    path = _write_ledger(repo, make_ledger(repo, [covered_row(repo)]))
    commit_all(repo.top, "the ledger")  # R4-6: verify reads the ledger of HEAD
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", str(path)], catch_exceptions=False)
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."]
    missing = CliRunner().invoke(main, ["tests", "ledger", "verify", str(repo.ledger_dir / "none.json")],
                                 catch_exceptions=False)
    assert missing.exit_code == 1
    assert len(missing.stderr.splitlines()) == 1 and "cannot be read" in missing.stderr
    assert str(repo.top) not in missing.stderr


#: R5-6: what a line of a proof patch that is not the committed one tells the user to do.
PATCH_COMMIT = "ledger verify reads the committed proof patch, so commit the patch, then run ledger verify"


def test_cli_ledger_verify_takes_a_work_tree_patch_with_other_line_ends_as_the_patch_of_head(repo, monkeypatch):
    # R5-6: the bytes compare with one line end, as the values of the ledger do (a core.autocrlf checkout).
    monkeypatch.chdir(repo.top)
    path = _write_ledger(repo, make_ledger(repo, [covered_row(repo)]))
    commit_all(repo.top, "the ledger and its proof patch")
    patch = repo.ledger_dir / "proofs" / "R001.patch"
    patch.write_bytes(patch.read_bytes().replace(b"\n", b"\r\n"))
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", str(path)], catch_exceptions=False)
    assert result.exit_code == 0 and result.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."]


@pytest.mark.parametrize("case", ["differs", "missing"])
def test_cli_ledger_verify_reads_each_proof_patch_from_head(repo, monkeypatch, case):
    # R5-6: verify read proofs/<key>.patch from the work tree, and the HEAD link skips the run files. So a work-tree
    # patch that the ledger names passed, while HEAD held another patch or none. Now verify reads the patch of HEAD,
    # and a work-tree copy that is not that blob gives one line.
    monkeypatch.chdir(repo.top)
    path = _write_ledger(repo, make_ledger(repo, [covered_row(repo)]))
    patch = repo.ledger_dir / "proofs" / "R001.patch"
    data = patch.read_bytes()
    if case == "differs":
        patch.write_bytes(data + b"# not the proof that the ledger names\n")
    else:
        patch.unlink()
    commit_all(repo.top, "the ledger, with another proof patch or none")
    patch.write_bytes(data)
    rel = f"{RUN_FOLDER}/proofs/R001.patch"
    line = {"differs": f"the proof patch {rel} in the work tree is not the one of HEAD: {PATCH_COMMIT}",
            "missing": f"HEAD holds no {rel}: {PATCH_COMMIT}"}[case]
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", str(path)], catch_exceptions=False)
    assert result.exit_code == 1 and result.stderr.splitlines() == [f"jacked tests: R001: {line}"], result.stderr
    commit_all(repo.top, "the proof patch that the ledger names")
    ready = CliRunner().invoke(main, ["tests", "ledger", "verify", str(path)], catch_exceptions=False)
    assert ready.exit_code == 0 and ready.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."]


def test_cli_ledger_verify_reads_the_run_folder_one_time(repo, monkeypatch):
    # R5-9: verify read the run folder three times (committed_ledger, _chain, the report check), and each read runs
    # git rev-parse --git-common-dir. Now the command reads it one time and gives it to each step.
    monkeypatch.chdir(repo.top)
    path = _write_ledger(repo, make_ledger(repo, [covered_row(repo)]))
    commit_all(repo.top, "the ledger")
    calls = []
    real = ledger.run_folder

    def counting(place):
        calls.append(place.ledger_dir)
        return real(place)

    from jacked.testdiet import ledger_command

    monkeypatch.setattr(ledger, "run_folder", counting)
    monkeypatch.setattr(ledger_command, "run_folder", counting)
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", str(path)], catch_exceptions=False)
    assert result.exit_code == 0, result.stderr
    assert len(calls) == 1, calls


def test_a_row_id_with_a_newline_and_an_escape_prints_one_line_with_no_escape_byte(repo, monkeypatch):
    monkeypatch.chdir(repo.top)
    test_id = "tests/a.py::t\x1b[31mred\nnext"
    path = _write_ledger(repo, make_ledger(repo, [make_row("R001", test_id, keeper=KEEPER, detects=None)]))
    commit_all(repo.top, "the ledger")  # R4-6: verify reads the ledger of HEAD
    result = CliRunner().invoke(main, ["tests", "ledger", "verify", str(path)], catch_exceptions=False)
    assert result.exit_code == 1
    assert "\x1b" not in result.stderr
    lines = result.stderr.splitlines()
    assert all(line.startswith("jacked tests: ") for line in lines)
    assert any("tests/a.py::t[31mred\\nnext" in line for line in lines)


def test_verify_never_raises_on_a_ledger_of_the_wrong_shape(repo):
    for data in ({}, {"rows": None}, {"rows": [None, 3]}, {"batches": [], "areas": [], "failing_sets": {}},
                 {"base_tree": 5, "rows": [make_row("R001", SUBJECT, keeper=KEEPER)]}):
        assert ledger.verify_ledger(data, repo.place)
    assert os.path.isdir(repo.ledger_dir)
