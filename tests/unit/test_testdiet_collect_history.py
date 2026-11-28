"""Tests moved from test_testdiet_collect.py, as they were.

The sections: ruling 43: HEAD is the last batch; R2-1: earlier batches are history.
"""

from __future__ import annotations

import pytest

from jacked.testdiet import ledger, tree
from tests._testdiet import git
from tests.unit.test_testdiet_ledger import (
    KEEPER,
    RUN_FOLDER,
    SUBJECT,
    World,
    commit_all,
    make_ledger,
    make_row,
)

from tests.unit import test_testdiet_collect as _base
from tests.unit.test_testdiet_collect import (
    SHAPE,
    SUBTRACTS,
    _batch_1_done,
    apply_batch,
    check_ids,
    collect_id,
    drop_shape,
    drop_subtracts,
    has_line,
    invoke,
    ledger_file,
    lister,
    read_ledger,
    shape_row,
    start,
    write_ledger,
)

#: The fixtures of test_testdiet_collect.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
here = _base.here
repo = _base.repo
world = _base.world


#: The ledger of the sample run, as a path from the top.
SUBJECT_LEDGER = f"{RUN_FOLDER}/ledger.json"


# --------------------------------------------------------------------------- ruling 43: HEAD is the last batch


def _head_line(world: World, batch: int, count: str, path: str) -> str:
    head = tree.rev(world.top, "HEAD^{tree}")
    final = read_ledger(world)["batches"][str(batch)]["after"]
    return (f"the tree of HEAD ({head[:12]}) differs from the after tree of batch {batch} ({final[:12]}) outside the "
            f"run files: {count}, such as {path}: a commit after the last batch changed the work, so check that change "
            "in a batch of its own (jacked tests ids)")


def test_ledger_verify_accepts_a_head_that_differs_from_the_last_batch_only_in_the_run_files(repo, here):
    # Ruling 43: the ledger commit after the last ids changes only ledger.json, a run file.
    _batch_1_done(repo)
    assert [p.text for p in ledger.verify_ledger(read_ledger(repo), repo.place) if p.row is None] == []


@pytest.mark.parametrize("change", ["drop-test", "edit-production"])
def test_ledger_verify_refuses_a_commit_after_the_last_batch(repo, here, change):
    # Ruling 43: a commit after the last ids that changes a test (or any file outside the run files) is refused,
    # with one line that names both trees. Before ruling 43, ledger verify checked only that the final tree exists.
    _batch_1_done(repo)
    if change == "drop-test":
        drop_subtracts(repo)()
        path = "tests/test_calc.py"
    else:
        path = "src/calc.py"
        (repo.top / path).write_bytes((repo.top / path).read_bytes() + b"\n# a change after the last batch\n")
    commit_all(repo.repo, "a change after the last ids")
    lines = [p.text for p in ledger.verify_ledger(read_ledger(repo), repo.place) if p.row is None]
    assert lines == [_head_line(repo, 1, "1 path", path)]
    result = invoke("ledger", "verify", str(ledger_file(repo)))
    assert result.exit_code == 1 and has_line(result, "differs from the after tree of batch 1"), result.stderr


def test_ledger_verify_refuses_a_ledger_with_no_batch_whose_head_is_not_base_tree(repo, here):
    # R4-2, probe P1b: ids passes batch 1, then one commit drops a test and empties batches and rows. With no batch
    # entry, verify ran no HEAD link and said "the ledger is ready: 0 rows". Now HEAD must be base_tree outside the
    # run files, and one line names both trees.
    _batch_1_done(repo)
    drop_subtracts(repo)()
    value = read_ledger(repo)
    value.update(batches={}, rows=[], id_command_sha=None)
    write_ledger(repo, value)
    commit_all(repo.repo, "drop a test and the batches")
    head = tree.rev(repo.top, "HEAD^{tree}")
    expected = (f"the tree of HEAD ({head[:12]}) differs from base_tree ({value['base_tree'][:12]}) outside the run "
                "files: 2 paths, such as tests/test_calc.py: the ledger has no batch, so no change of the work has a "
                "check; check each change in a batch (jacked tests ids)")
    assert [p.text for p in ledger.verify_ledger(read_ledger(repo), repo.place)] == [expected]
    result = invoke("ledger", "verify", str(ledger_file(repo)))
    assert result.exit_code == 1 and result.stderr.splitlines() == [f"jacked tests: {expected}"], result.stderr


def test_ledger_verify_accepts_a_ledger_with_no_batch_whose_head_is_base_tree(repo, here):
    # The control of R4-2: a fresh ledger, committed alone, changes only run files.
    write_ledger(repo, make_ledger(repo, []))
    commit_all(repo.repo, "the ledger")
    assert ledger.verify_ledger(read_ledger(repo), repo.place) == []


def test_ledger_verify_reads_the_ledger_of_head_and_refuses_a_work_tree_ledger_that_differs(repo, here):
    # R4-6: verify read the ledger file of the work tree, and the HEAD link skips the run files, so a committed ledger
    # that differs from the checked file passed. Now verify reads ledger.json from HEAD, and a work-tree ledger that
    # is not the blob of HEAD gives one line.
    _batch_1_done(repo)
    value = read_ledger(repo)
    value["rows"] = [row for row in value["rows"] if row["key"] != "R002"]
    write_ledger(repo, value)
    line = (f"the ledger {SUBJECT_LEDGER} in the work tree is not the ledger.json of HEAD: ledger verify reads the "
            "committed ledger, so commit the ledger, then run ledger verify")
    result = invoke("ledger", "verify", str(ledger_file(repo)))
    assert result.exit_code == 1 and result.stderr.splitlines() == [f"jacked tests: {line}"], result.stderr
    commit_all(repo.repo, "the ledger with no R002")
    verify = invoke("ledger", "verify", str(ledger_file(repo)))  # the committed ledger is checked: R001 has no proof
    assert verify.exit_code == 1 and f"jacked tests: {line}" not in verify.stderr.splitlines(), verify.stderr


def test_ledger_verify_refuses_a_ledger_that_head_does_not_hold(repo, here):
    write_ledger(repo, make_ledger(repo, []))
    line = (f"HEAD holds no {SUBJECT_LEDGER}: ledger verify reads the committed ledger, so commit the ledger, then "
            "run ledger verify")
    result = invoke("ledger", "verify", str(ledger_file(repo)))
    assert result.exit_code == 1 and result.stderr.splitlines() == [f"jacked tests: {line}"], result.stderr


# --------------------------------------------------------------------------- R2-1: earlier batches are history


ADDS_BODY = b"def test_adds():\n    assert add(1, 2) == 3\n"


#: The start of the line of a checked batch whose rows changed: the ledger of its after tree is the history (ruling 53).
HISTORY_LINE = "batch 1: its applied rows are not the rows of batch 1 in the ledger of its after tree"


def drop_adds(world: World):
    def edit():
        path = world.top / "tests" / "test_calc.py"
        path.write_bytes(path.read_bytes().replace(ADDS_BODY, b""))
    return edit


def both(*edits):
    return lambda: [edit() for edit in edits]


def later_batch(world: World, number: int, before: str, tree_edit, ledger_edit=None):
    """Batch ``number``: ``tree_edit``, its rows applied, then ``ledger_edit`` of the ledger value, commit, ids."""
    tree_edit()
    value = read_ledger(world)
    for row in value["rows"]:
        if row["batch"] == number:
            row["status"] = "applied"
    if ledger_edit is not None:
        ledger_edit(value)
    write_ledger(world, value)
    commit_all(world.repo, f"batch {number}")
    after = collect_id()
    return after, check_ids(before, after, ledger_file(world), batch=number)


def _add_rename(value):  # the reviewer's probe: a retain rename with an earlier batch number
    value["rows"].append(make_row("R009", SUBJECT, mark="retain", kind=None, status="applied", batch=1,
                                  renamed_to=[KEEPER], protected="security"))


def _add_cut(value):
    value["rows"].append(make_row("R009", SUBJECT, mark="delete", kind="covered", status="applied", batch=1,
                                  keeper=KEEPER))


def _edit_cut(value):
    value["rows"][0]["id"] = SUBJECT  # R001 cut the shape test in batch 1; now it claims test_adds


def _flip(value):
    row = next(row for row in value["rows"] if row["key"] == "R003")
    row.update(status="applied", batch=1)


PROPOSED = make_row("R003", SUBJECT, mark="delete", kind="covered", keeper=KEEPER, status="proposed")


@pytest.mark.parametrize("number", [0])
def test_an_applied_row_with_a_batch_below_1_cannot_explain_a_removal(repo, here, number):
    # The flow of ids; test_testdiet_idrules_rows.py refuses each batch below 1 on data.
    # The advisor's check of R2-1: batch 0 and -1 have no entry, so history never reads them.
    first = _batch_1_done(repo)

    def add(value):
        value["rows"].append(make_row("R009", SUBJECT, mark="retain", kind=None, status="applied", batch=number,
                                      renamed_to=[KEEPER]))

    _, result = later_batch(repo, 2, first, both(drop_subtracts(repo), drop_adds(repo)), add)
    assert result.exit_code == 1, result.stderr
    # The row shape check refuses the batch, so the row is never counted (a pin of that guard).
    assert has_line(result, "R009: the row cannot be read, so the ID check cannot count it")
    assert has_line(result, f"the test {SUBJECT} is gone after batch 2, and no applied delete")
    assert set(read_ledger(repo)["batches"]) == {"1"}


@pytest.mark.parametrize("case", ["added-rename", "edited-cut"])
def test_a_later_commit_cannot_give_batch_1_a_row_that_explains_a_removal(repo, here, case):
    # The flow of ids: a new row (the reviewer's probe) and a changed row. test_testdiet_batch_history.py gives each
    # change of a row of a batch (new, changed, a status, a restore that is not exact) to the rule, on data.
    rows = [shape_row(), make_row("R002", SUBTRACTS, kind="shape", batch=2)]
    if case == "flipped-proposed":
        rows.append(PROPOSED)
    first = _batch_1_done(repo, rows)
    edit = {"added-rename": _add_rename, "added-cut": _add_cut, "edited-cut": _edit_cut, "flipped-proposed": _flip}
    _, result = later_batch(repo, 2, first, both(drop_subtracts(repo), drop_adds(repo)), edit[case])
    assert result.exit_code == 1
    assert has_line(result, HISTORY_LINE)
    assert set(read_ledger(repo)["batches"]) == {"1"}


def test_the_history_of_each_earlier_batch_is_checked_at_batch_3(repo, here):
    # It kills the mutant "only batch N-1 is history".
    rows = [shape_row(), make_row("R002", SUBTRACTS, kind="shape", batch=2)]
    first = _batch_1_done(repo, rows)
    second, result = later_batch(repo, 2, first, drop_subtracts(repo))
    assert result.exit_code == 0, result.stderr
    commit_all(repo.repo, "the ledger of batch 2")
    _, result = later_batch(repo, 3, second, drop_adds(repo), _add_rename)
    assert result.exit_code == 1
    assert has_line(result, HISTORY_LINE)


def test_an_edit_of_the_evidence_of_an_earlier_row_passes(repo, here):
    first = _batch_1_done(repo)
    _, result = later_batch(repo, 2, first, drop_subtracts(repo),
                            lambda value: value["rows"][0].update(detects="a better text for the evidence"))
    assert result.exit_code == 0, result.stderr


@pytest.mark.parametrize("change", ["removed"])
def test_ledger_verify_refuses_a_row_that_changes_after_the_last_ids(repo, here, change):
    # The quality reviewer's note (R3-1; restored in R4-5): ledger.json is a run file, so ruling 43 does not see a row
    # that is removed or edited after the last ids. The ledger in the after tree of the last batch does (ruling 53).
    _batch_1_done(repo)
    value = read_ledger(repo)
    if change == "removed":
        value["rows"] = [row for row in value["rows"] if row["key"] != "R001"]
        such = "the row R001 is gone"
    else:
        value["rows"][0]["id"] = SUBJECT
        such = "the row R001 changed"
    write_ledger(repo, value)
    commit_all(repo.repo, "a row changes after the last ids")
    verify = [p.text for p in ledger.verify_ledger(read_ledger(repo), repo.place) if p.row is None]
    assert f"{HISTORY_LINE} (1 change, such as {such}): the rows of a batch are history, and only the restore of a " \
           "cut test can change one" in verify, verify


def _restore_shape(world: World):
    return lambda: git(world.repo, "checkout", world.base_commit, "--", "tests/test_shape.py")


def _restore_r001(reason: str | None = "the shape test guards the parser after all"):
    def edit(value):
        row = next(row for row in value["rows"] if row["key"] == "R001")
        row.update(mark="retain", kind=None, status="applied", batch=2, restore_reason=reason)
    return edit


def test_the_ruling_4_restore_turns_the_old_cut_row_into_a_retain_row_in_place(repo, here):
    # R3-2, the reviewer's probe at 101132cf: batch 1 deletes tests/test_shape.py (R001, applied). Batch 2 restores
    # the file and turns R001 into retain, applied, batch 2, with restore_reason. Before ruling 47, ids refused it.
    first = _batch_1_done(repo)
    _, result = later_batch(repo, 2, first, both(_restore_shape(repo), drop_subtracts(repo)), _restore_r001())
    assert result.exit_code == 0, result.stderr
    commit_all(repo.repo, "the ledger of batch 2")
    verify = [p.text for p in ledger.verify_ledger(read_ledger(repo), repo.place) if p.row is None]
    assert not [line for line in verify if line.startswith("batch ")], verify


@pytest.mark.parametrize("case", ["no-reason", "test-not-back"])
def test_a_restore_without_its_reason_or_its_test_is_refused(repo, here, case):
    # Ruling 47 accepts exactly the restore: with its reason, and with each cut test back in the after tree.
    first = _batch_1_done(repo)
    tree_edit = drop_subtracts(repo) if case == "test-not-back" else both(_restore_shape(repo), drop_subtracts(repo))
    edit = _restore_r001(None if case == "no-reason" else "the shape test guards the parser after all")
    _, result = later_batch(repo, 2, first, tree_edit, edit)
    assert result.exit_code == 1, result.stderr
    if case == "no-reason":
        assert has_line(result, f"{HISTORY_LINE} (1 change, such as the row R001 is gone)")
    else:
        assert has_line(result, f"R001: the row restores the test {SHAPE}, and it is not in the tests after batch 2")


@pytest.mark.parametrize("damage", ["no-ref", "extra-key", "int-ref", "bad-key"])
def test_ids_refuses_a_batch_entry_with_the_line_of_ledger_verify(repo, here, damage):
    # Quality F2: ids and ledger verify read the field batches with one parser.
    after = _batch_1_done(repo)
    value = read_ledger(repo)
    entry = value["batches"]["1"]
    if damage == "no-ref":
        del entry["before_ref"]
    elif damage == "extra-key":
        entry["note"] = "x"
    elif damage == "int-ref":
        entry["before_ref"] = 7
    else:
        value["batches"]["one"] = dict(entry)
    write_ledger(repo, value)
    commit_all(repo.repo, "a damaged entry of batch 1")
    later = apply_batch(repo, 2, drop_subtracts(repo))
    data = ledger_file(repo).read_bytes()
    result = check_ids(after, later, ledger_file(repo), batch=2)
    assert result.exit_code == 1
    verify = [p.text for p in ledger.verify_ledger(read_ledger(repo), repo.place) if p.row is None]
    # The lines of the field batches must agree. The line of ruling 43 (HEAD holds batch 2, which has no entry
    # yet) is a check of verify only, as the gap line is.
    shared = [line for line in verify if "gap" not in line and not line.startswith("the tree of HEAD")]
    assert shared and all(has_line(result, line) for line in shared), (verify, result.stderr)
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_a_ledger_whose_batch_numbers_have_a_gap(repo, here):
    after = _batch_1_done(repo)
    value = read_ledger(repo)
    value["batches"]["3"] = dict(value["batches"]["1"])
    write_ledger(repo, value)
    commit_all(repo.repo, "a gap")
    later = apply_batch(repo, 2, drop_subtracts(repo))
    result = check_ids(after, later, ledger_file(repo), batch=2)
    assert result.exit_code == 1
    assert has_line(result, "the batch numbers have a gap: a ledger has batch 1 to N with no number left out")


def test_ids_writes_only_the_next_batch(repo, here):
    before = start(repo, [shape_row(batch=2)])
    after = apply_batch(repo, 2, drop_shape(repo))
    data = ledger_file(repo).read_bytes()
    for number in (2, 3):
        result = check_ids(before, after, ledger_file(repo), batch=number)
        assert result.exit_code == 1
        assert (f"jacked tests: batch {number} is not the next batch: ids checks only batch 1 of this ledger"
                in result.stderr.splitlines())
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_two_refs_with_different_commands(repo, here):
    before = start(repo, [shape_row()])
    drop_shape(repo)()
    value = read_ledger(repo)
    value["rows"][0]["status"] = "applied"
    write_ledger(repo, value)
    commit_all(repo.repo, "batch 1")
    after = collect_id(*lister("--other"))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert "the two refs have different commands" in result.stderr


def test_ids_refuses_a_ref_whose_command_is_not_the_id_command_of_the_ledger(repo, here):
    before = start(repo, [shape_row()], id_command_sha="ab" * 32)
    after = apply_batch(repo, 1, drop_shape(repo))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["jacked tests: the command of the refs is not the id_command_sha of the "
                                          "ledger: each batch uses the command of the first batch"]
