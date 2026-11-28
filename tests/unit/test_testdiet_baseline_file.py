"""Tests for the baseline evidence of a run folder: ``baseline.json``, its writer and its check in ``ledger verify``.

``ledger verify`` of a ledger in a run folder reads the baseline from the evidence of HEAD, never from the
history store, so it gives one result in each clone with the history of the branch. The writer
(``baseline.write_evidence``, used by ``jacked tests ids`` and by ``jacked tests ledger baseline``) reads the
store, applies the proof rule of ``seen``, and writes exactly the fields that the checks read. Each test uses a
real git repository and a real history store.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from jacked.testdiet import baseline, baseline_file, ledger, ledger_rows, privacy
from jacked.testdiet.ledger_model import Check
from jacked.testdiet.privacy import Machine
from tests._testdiet import git, make_case
from tests.unit.test_testdiet_clone_verify import clone, ready_run, verify_in
from tests.unit.test_testdiet_collect import (
    SUBTRACTS,
    apply_batch,
    check_ids,
    invoke,
    ledger_file,
    read_ledger,
    start,
)
from tests.unit.test_testdiet_ledger import (
    BASE_TESTS,
    FAKE_MACHINE,
    KEEPER,
    NO_EVIDENCE,
    RUN_FOLDER,
    SUBJECT,
    World,
    _write_ledger,
    commit_all,
    covered_row,
    make_ledger,
    make_row,
    make_world,
    prove,
    record,
    texts,
)

REL = f"{RUN_FOLDER}/baseline.json"
#: The end of each line about evidence that is missing or is not the evidence of the ledger.
WRITE = ("write it with jacked tests ledger baseline <ledger> in the clone that recorded the baseline run, commit it "
         "with the ledger, then run ledger verify")
COMMIT = "ledger verify reads the committed evidence, so commit it with the ledger, then run ledger verify"
NO_PROOF = "the baseline run proves no base tree"


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    found = make_world(tmp_path, monkeypatch)
    monkeypatch.chdir(found.top)
    return found


@pytest.fixture(autouse=True)
def _fixed_machine(monkeypatch):
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


def ready(world: World) -> dict:
    """A ledger with one cut row and its committed evidence, which verify accepts."""
    value = make_ledger(world, [covered_row(world)])
    assert (world.ledger_dir / "baseline.json").is_file()
    assert ledger.verify_ledger(value, world.place) == []
    return value


def evidence(world: World) -> dict:
    return json.loads((world.ledger_dir / "baseline.json").read_bytes())


def recommit(world: World, value: dict, data: bytes) -> None:
    """Commit ``data`` as the evidence, with its SHA-256 in the ledger: only the content is wrong."""
    (world.ledger_dir / "baseline.json").write_bytes(data)
    git(world.top, "add", "--", REL)
    git(world.top, "commit", "-q", "-m", "other evidence", "--", REL)
    value["baseline_sha"] = hashlib.sha256(data).hexdigest()


def edited(world: World, value: dict, change) -> None:
    found = evidence(world)
    change(found)
    recommit(world, value, baseline_file.evidence_bytes(found))


def _drop(name):
    return lambda found: found.pop(name)


def _set(name, item):
    return lambda found: found.__setitem__(name, item)


def _first_case(index, item):
    def change(found):
        found["tests"][0][index] = item
    return change


#: Each change of the committed evidence, and the line of verify for it.
CONTENT = {
    "tree": (_set("tree", "ab" * 20), f"{NO_PROOF}: the baseline evidence is of a different tree than base_tree: "
                                      f"{WRITE}"),
    "command": (_set("command_sha", "f0" * 32), f"{NO_PROOF}: the baseline evidence is of a different gate "
                                                f"command than gate_command_sha: {WRITE}"),
    "unknown-field": (_set("extra", 1), "the baseline evidence is not in the form of jacked tests ledger baseline "
                                        f"(a field is not known): {WRITE}"),
    "missing-field": (_drop("runs"), "the baseline evidence is not in the form of jacked tests ledger baseline "
                                     f"(a field is missing): {WRITE}"),
    "bad-schema": (_set("schema", 2), "the baseline evidence is not in the form of jacked tests ledger baseline "
                                      f"(the field schema): {WRITE}"),
    "bad-state": (_first_case(1, "green"), "the baseline evidence is not in the form of jacked tests ledger "
                                           f"baseline (the field tests): {WRITE}"),
    "bad-other-run": (_set("runs", [{"id": "x", "tests": []}]), "the baseline evidence is not in the form of "
                                                                f"jacked tests ledger baseline (the field runs): {WRITE}"),
    "private": (_first_case(2, "/home/zed9/tests/test_calc.py"),
                "the baseline evidence holds a private value of this machine"),
}


@pytest.mark.parametrize("name", sorted(CONTENT))
def test_committed_evidence_that_is_not_the_evidence_of_the_ledger_refuses_each_cut(world, name):
    value = ready(world)
    change, line = CONTENT[name]
    edited(world, value, change)
    problems = ledger.verify_ledger(value, world.place)
    assert texts(problems, None) == [line]
    assert texts(problems, "R001") == ["a delete row needs a baseline that proves the base tree"]


@pytest.mark.parametrize("data, start", [
    (b"{", "the baseline evidence is not valid JSON ("),
    (b'{"schema": 1, "schema": 1}', "the baseline evidence is not valid JSON (a key is in one object two times)"),
    (b"[]", "the baseline evidence is not a JSON object"),
])
def test_committed_evidence_that_is_not_one_json_object_refuses_each_cut(world, data, start):
    value = ready(world)
    recommit(world, value, data)
    (line,) = texts(ledger.verify_ledger(value, world.place), None)
    assert line.startswith(start) and line.endswith(f": {WRITE}"), line


def _other_run(world: World, value: dict) -> str:
    newer = record(world, "20261126T110000")
    value["baseline_run"] = newer
    return (f"{NO_PROOF}: the baseline evidence is of the run {world.baseline}, and the ledger names the run "
            f"{newer}: {WRITE}")


#: Each change of the ledger or of the work tree after the evidence was committed, and the line of verify.
AFTER = {
    "no-sha": lambda w, v: (v.__setitem__("baseline_sha", None),
                            f"the ledger has no baseline_sha, the SHA-256 of the baseline evidence: {WRITE}")[1],
    "other-sha": lambda w, v: (v.__setitem__("baseline_sha", "0" * 64),
                               f"the SHA-256 of {REL} is not the baseline_sha of the ledger: {WRITE}")[1],
    "other-run": _other_run,
    "work-tree-differs": lambda w, v: (
        (w.ledger_dir / "baseline.json").write_bytes(baseline_file.evidence_bytes({**evidence(w), "tests": []})),
        f"the baseline evidence {REL} in the work tree is not the one of HEAD: {COMMIT}")[1],
    "work-tree-missing": lambda w, v: ((w.ledger_dir / "baseline.json").unlink(),
                                       f"the baseline evidence {REL} is not in the work tree as HEAD holds it: "
                                       f"{COMMIT}")[1],
    # F5 of the review: a work-tree copy that does not parse gets its own fix, not the write line.
    "work-tree-broken": lambda w, v: ((w.ledger_dir / "baseline.json").write_bytes(b"{not json"),
                                      f"the baseline evidence {REL} in the work tree does not parse, so restore it "
                                      f"from HEAD (git checkout HEAD -- {REL}), then run ledger verify")[1],
}


@pytest.mark.parametrize("name", sorted(AFTER))
def test_a_change_after_the_evidence_was_written_refuses_each_cut(world, name):
    value = ready(world)
    line = AFTER[name](world, value)
    problems = ledger.verify_ledger(value, world.place)
    assert texts(problems, None) == [line]
    assert texts(problems, "R001") == ["a delete row needs a baseline that proves the base tree"]


def test_a_work_tree_copy_with_other_line_ends_is_the_evidence_of_head(world):
    value = ready(world)
    path = world.ledger_dir / "baseline.json"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert ledger.verify_ledger(value, world.place) == []


# --------------------------------------------------------------------------- the writer


def test_the_evidence_holds_each_field_that_the_checks_read_with_no_cap(world):
    # No cap and no dropped field: each case of the run and each other recorded run of the base tree is in the
    # evidence, and the baseline that verify reads from it is the baseline that ids reads from the store.
    many = [make_case(test_id, file, 1.0, state) for test_id, file, state in BASE_TESTS]
    many += [make_case(f"tests/test_more.py::test_case_{n}", "tests/test_more.py", 0.5) for n in range(3000)]
    run_id = record(world, "20261126T110000", tests=many)
    older = record(world, "20261120T090000", command_sha="f1" * 32,
                   tests=[make_case("tests/test_old.py::test_old", "tests/test_old.py", None, "skipped")])
    value = make_ledger(world, [covered_row(world)], baseline_run=run_id)
    found = evidence(world)
    assert set(found) == set(baseline_file.EVIDENCE_FIELDS)
    assert len(found["tests"]) == len(many)
    assert {run["id"] for run in found["runs"]} == {world.baseline, older}
    check = Check(ledger=value, place=world.place, folder=RUN_FOLDER)
    fields, reason = baseline_file.head_evidence(check)
    assert reason == ""
    from_store, _ = baseline.load_baseline(world.store, value, baseline.store.read_runs(world.store))
    assert baseline.Baseline(**fields) == from_store
    assert ledger.verify_ledger(value, world.place) == []


def test_the_writer_refuses_evidence_that_holds_a_private_value_and_writes_nothing(world):
    run_id = record(world, "20261126T110000",
                    tests=[make_case(test_id, "/home/zed9/repo/" + file, 1.0, state)
                           for test_id, file, state in BASE_TESTS])
    value = make_ledger(world, [covered_row(world)], baseline_run=run_id, evidence=False)
    _, line = baseline.write_evidence(baseline.EvidencePlace(world.store, world.top, RUN_FOLDER), value)
    assert line == "the baseline evidence holds a private value of this machine"
    assert not (world.ledger_dir / "baseline.json").exists() and "baseline_sha" not in value


def test_the_writer_refuses_a_link_in_place_of_the_evidence(world, tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_bytes(b"")
    (world.ledger_dir / "baseline.json").symlink_to(target)
    value = make_ledger(world, [covered_row(world)], evidence=False)
    _, line = baseline.write_evidence(baseline.EvidencePlace(world.store, world.top, RUN_FOLDER), value)
    assert line is not None and line.startswith("the baseline evidence cannot be written ("), line
    assert target.read_bytes() == b"" and "baseline_sha" not in value


# --------------------------------------------------------------------------- jacked tests ledger baseline


def test_ledger_baseline_gives_a_ledger_with_no_batch_its_evidence_for_verify_in_a_fresh_clone(world, tmp_path,
                                                                                            monkeypatch):
    # Each cut is proposed, so no batch runs ids: the command writes the evidence.
    value = make_ledger(world, [covered_row(world, status="proposed", protected="security")], evidence=False)
    path = _write_ledger(world, value)
    commit_all(world.repo, "the ledger")
    first = invoke("ledger", "verify", str(path))
    assert first.exit_code == 1 and f"jacked tests: {NO_EVIDENCE}" in first.stderr.splitlines(), first.stderr
    result = invoke("ledger", "baseline", str(path))
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == [f"jacked tests: the baseline evidence is written to {REL}: commit it with "
                                          "the ledger, then run ledger verify."]
    assert read_ledger(world)["baseline_sha"] == hashlib.sha256((world.ledger_dir / "baseline.json").read_bytes()) \
        .hexdigest()
    commit_all(world.repo, "the baseline evidence")
    assert invoke("ledger", "verify", str(path)).stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."]
    second = verify_in(clone(world, tmp_path / "second-clone"), monkeypatch)
    assert second.exit_code == 0 and second.stderr.splitlines() == ["jacked tests: the ledger is ready: 1 row."], \
        second.stderr


def test_ledger_baseline_refuses_a_run_that_is_not_in_the_store_and_writes_nothing(world):
    value = make_ledger(world, [covered_row(world)], evidence=False, baseline_run="20261126T090000000000Z-00000000")
    path = _write_ledger(world, value)
    before = path.read_bytes()
    result = invoke("ledger", "baseline", str(path))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["jacked tests: the baseline run is not in the history of this clone, so the "
                                          "baseline evidence cannot be written"]
    assert path.read_bytes() == before and not (world.ledger_dir / "baseline.json").exists()


def test_ledger_baseline_refuses_a_ledger_that_is_not_in_a_run_folder(world):
    other = world.top / "notes" / "ledger.json"
    other.parent.mkdir()
    other.write_bytes(json.dumps(make_ledger(world, [], evidence=False)).encode("ascii"))
    result = invoke("ledger", "baseline", str(other))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "jacked tests: ledger baseline writes the baseline evidence of a run folder, so the ledger must be the file "
        "ledger.json of a run folder docs/test-diet/<name> of the work tree"]
    assert not (other.parent / "baseline.json").exists()


# --------------------------------------------------------------------------- jacked tests ids


def test_ids_writes_no_evidence_for_a_ledger_whose_rows_need_no_baseline(world):
    ready_run(world)
    assert not (world.ledger_dir / "baseline.json").exists()
    assert read_ledger(world).get("baseline_sha") is None


def _absent_run(world: World) -> tuple[str, str]:
    return ("20261126T090000000000Z-00000000",
            "the baseline run is not in the history of this clone, so ids cannot read the baseline that this batch needs")


def _private_run(world: World) -> tuple[str, str]:
    run_id = record(world, "20261126T110000",
                    tests=[make_case(test_id, "/home/zed9/repo/" + file, 1.0, state)
                           for test_id, file, state in BASE_TESTS])
    return run_id, "the baseline evidence holds a private value of this machine"


@pytest.mark.parametrize("make_run", [_absent_run, _private_run], ids=["not-in-the-store", "private-value"])
def test_ids_refuses_a_batch_whose_ledger_needs_evidence_that_it_cannot_write(world, make_run):
    # Batch 1 renames a test; a proposed cut of the ledger needs the baseline. ids writes nothing on a refusal:
    # no evidence, no baseline_sha and no batch entry.
    run_id, line = make_run(world)
    rows = [make_row("R001", SUBTRACTS, mark="retain", kind=None, batch=1,
                     renamed_to=["tests/test_calc.py::test_minus"]),
            prove(world, make_row("R002", "tests/test_calc.py::test_adds", keeper="tests/test_keep.py::test_adds_again",
                                  status="proposed", protected="security"), subject="failed", keeper="failed")]
    before = start(world, rows, baseline_run=run_id)

    def rename():
        path = world.top / "tests" / "test_calc.py"
        path.write_bytes(path.read_bytes().replace(b"def test_subtracts():", b"def test_minus():"))
    after = apply_batch(world, 1, rename)
    result = check_ids(before, after, ledger_file(world))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [f"jacked tests: {line}"]
    value = read_ledger(world)
    assert not (world.ledger_dir / "baseline.json").exists() and value["batches"] == {}
    assert value.get("baseline_sha") is None


# --------------------------------------------------------------------------- the machine of the check


@pytest.mark.parametrize("word", [*baseline_file.EVIDENCE_FIELDS, *baseline_file.OTHER_RUN_FIELDS])
def test_a_host_name_that_is_a_field_of_the_evidence_is_not_a_private_value(world, monkeypatch, word):
    # A machine named "runner" or "tree" (a self-hosted CI box) must not refuse the keys of the evidence.
    monkeypatch.setattr(privacy, "machine_values", lambda: Machine(host=f"{word}.example", login="zed9",
                                                                   home="/home/zed9"))
    value = make_ledger(world, [covered_row(world)])
    assert (world.ledger_dir / "baseline.json").is_file()
    assert ledger.verify_ledger(value, world.place) == []


def test_the_evidence_of_another_machine_passes_verify_on_a_hosted_ci_runner(world, monkeypatch):
    # Written here, verified on a GitHub-hosted runner: its login is "runner" and its home is /home/runner.
    value = ready(world)
    monkeypatch.setattr(privacy, "machine_values", lambda: Machine(host="fv-az1234-56", login="runner",
                                                                   home="/home/runner"))
    assert ledger.verify_ledger(value, world.place) == []


# --------------------------------------------------------------------------- the commit of the evidence


def test_ids_names_the_evidence_in_its_pass_line_and_verify_names_a_file_that_is_not_committed(world):
    row = prove(world, make_row("R001", "tests/test_shape.py::test_shape_one", kind="shape", batch=1),
                subject="passed")
    before = start(world, [row])
    after = apply_batch(world, 1, lambda: git(world.repo, "rm", "-q", "tests/test_shape.py"))
    result = check_ids(before, after, ledger_file(world))
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: batch 1 checked; commit the ledger and its baseline evidence "
                                          f"{REL} before the next collect."]
    # The user commits the ledger alone, by its path.
    git(world.top, "commit", "-q", "-m", "the ledger of batch 1", "--", f"{RUN_FOLDER}/ledger.json")
    first = invoke("ledger", "verify", str(ledger_file(world)))
    assert first.exit_code == 1
    assert first.stderr.splitlines() == [f"jacked tests: HEAD holds no {REL}, the baseline evidence: {COMMIT}",
                                         "jacked tests: R001: a delete row needs a baseline that proves the base tree"]
    git(world.top, "add", "--", REL)
    git(world.top, "commit", "-q", "-m", "the baseline evidence", "--", REL)
    assert invoke("ledger", "verify", str(ledger_file(world))).stderr.splitlines() == [
        "jacked tests: the ledger is ready: 1 row."]


def test_ids_of_a_ledger_that_needs_no_evidence_keeps_its_pass_line(world):
    rows = [make_row("R001", SUBTRACTS, mark="retain", kind=None, batch=1,
                     renamed_to=["tests/test_calc.py::test_minus"])]
    before = start(world, rows)

    def rename():
        path = world.top / "tests" / "test_calc.py"
        path.write_bytes(path.read_bytes().replace(b"def test_subtracts():", b"def test_minus():"))
    result = check_ids(before, apply_batch(world, 1, rename), ledger_file(world))
    assert result.stderr.splitlines() == ["jacked tests: batch 1 checked; commit the ledger before the next collect."]


GITHUB = Machine(host="fv-az1234-56", login="runner", home="/home/runner")
RUNNER_TEST = "tests/runner/test_a.py::test_x"


def _runner_world(world: World) -> dict:
    """A ready ledger whose evidence, row and proof patch each name a test in a folder "runner"."""
    run_id = record(world, "20261126T110000",
                    tests=[*(make_case(test_id, file, 1.0, state) for test_id, file, state in BASE_TESTS),
                           make_case(RUNNER_TEST, "tests/runner/test_a.py", 1.0)])
    row = prove(world, make_row("R001", SUBJECT, keeper=KEEPER, detects=f"the same as {RUNNER_TEST}"),
                subject="failed", keeper="failed", patch=b"--- a/tests/runner/test_a.py\n+++ b/tests/runner/test_a.py\n")
    value = make_ledger(world, [row], baseline_run=run_id)
    assert ledger.verify_ledger(value, world.place) == []
    return value


def test_verify_on_a_hosted_runner_still_refuses_its_home_path(world, monkeypatch):
    value = _runner_world(world)
    monkeypatch.setattr(privacy, "machine_values", lambda: GITHUB)
    value["rows"][0]["detects"] = "see /home/runner/work/notes"
    problems = ledger.verify_ledger(value, world.place)
    assert "the field detects holds a private value of this machine" in texts(problems, "R001")


def test_ids_runs_the_full_check_so_the_login_in_a_path_is_refused_where_the_ledger_is_written(world, monkeypatch):
    monkeypatch.setattr(privacy, "machine_values", lambda: GITHUB)
    row = make_row("R001", SUBJECT, mark="retain", kind=None, detects=f"the same as {RUNNER_TEST}")
    check = Check(ledger=make_ledger(None, [row]), place=world.place, full_privacy=True)
    ledger_rows.check_static(check, world.top)
    assert "the field detects holds a private value of this machine" in [p.text for p in check.problems]
    assert ledger_rows.static_problems(make_ledger(None, [row]), world.top) == []


# --------------------------------------------------------------------------- ids keeps the evidence current


def _two_batches(world: World, between=None):
    """Batch 1 cuts test_shape_one (ids writes the evidence), then batch 2 renames test_subtracts.

    ``between`` runs after the commit of batch 1. Returns the result of the ids of batch 2.
    """
    rows = [prove(world, make_row("R001", "tests/test_shape.py::test_shape_one", kind="shape", batch=1),
                  subject="passed"),
            make_row("R002", SUBTRACTS, mark="retain", kind=None, batch=2, renamed_to=["tests/test_calc.py::test_minus"])]
    before = start(world, rows)
    after = apply_batch(world, 1, lambda: git(world.repo, "rm", "-q", "tests/test_shape.py"))
    assert check_ids(before, after, ledger_file(world)).exit_code == 0
    commit_all(world.repo, "the ledger and the evidence of batch 1")
    if between is not None:
        between()

    def rename():
        path = world.top / "tests" / "test_calc.py"
        path.write_bytes(path.read_bytes().replace(b"def test_subtracts():", b"def test_minus():"))
    return check_ids(after, apply_batch(world, 2, rename), ledger_file(world), batch=2)


def test_ids_keeps_the_committed_evidence_when_the_store_has_no_new_run(world):
    result = _two_batches(world)
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: batch 2 checked; commit the ledger before the next collect."]
    assert git(world.top, "status", "--porcelain", "--", REL) == ""


def test_ids_rewrites_the_evidence_when_the_store_has_a_new_run_of_the_base_tree(world):
    # The lead's ruling: ids compares the live store with the committed evidence each time it runs. A run of the
    # base tree that the store got after batch 1 is a part of the evidence of the dead-target check, so ids writes
    # the evidence again, and its line says to commit it. After an ids, the two cannot disagree.
    newer = []
    result = _two_batches(world, lambda: newer.append(record(world, "20261127T090000", command_sha="f1" * 32)))
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: batch 2 checked; commit the ledger and its baseline evidence "
                                          f"{REL} before the next collect."]
    assert newer[0] in {run["id"] for run in evidence(world)["runs"]}
    assert read_ledger(world)["baseline_sha"] == hashlib.sha256((world.ledger_dir / "baseline.json")
                                                                .read_bytes()).hexdigest()
    commit_all(world.repo, "the ledger of batch 2 and the new evidence")
    assert invoke("ledger", "verify", str(ledger_file(world))).stderr.splitlines() == [
        "jacked tests: the ledger is ready: 2 rows."]


def test_ids_runs_the_full_check_on_the_proof_patch_of_each_counted_row(world, monkeypatch):
    # The lead's ruling: ids, on the recording machine, runs the full privacy check (the login too) on the proof
    # patch of each row that it counts, as for the evidence. verify then checks only the home path and the host.
    monkeypatch.setattr(privacy, "machine_values", lambda: GITHUB)
    row = prove(world, make_row("R001", "tests/test_shape.py::test_shape_one", kind="shape", batch=1),
                subject="passed", patch=b"--- a/srv/runner/x.py\n+++ b/srv/runner/x.py\n")
    before = start(world, [row])
    after = apply_batch(world, 1, lambda: git(world.repo, "rm", "-q", "tests/test_shape.py"))
    result = check_ids(before, after, ledger_file(world))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["jacked tests: R001: the proof patch file holds a private value of this "
                                          "machine"], result.stderr


def test_ids_reads_the_baseline_one_time(world, monkeypatch):
    # F5 of the review: reconcile read the baseline for its checks, then the writer of the evidence read it again.
    calls = []
    real = baseline.load_baseline
    monkeypatch.setattr(baseline, "load_baseline", lambda *args: calls.append(args[1].get("baseline_run")) or
                        real(*args))
    row = prove(world, make_row("R001", "tests/test_shape.py::test_shape_one", kind="shape", batch=1),
                subject="passed")
    before = start(world, [row])
    after = apply_batch(world, 1, lambda: git(world.repo, "rm", "-q", "tests/test_shape.py"))
    result = check_ids(before, after, ledger_file(world))
    assert result.exit_code == 0, result.stderr
    assert calls == [world.baseline]
