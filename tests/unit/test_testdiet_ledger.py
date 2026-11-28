"""Tests for the ledger of /test-diet: ``jacked tests ledger verify``.

Each test builds a real git repository (``make_repo``) and a real history
store (``store_run``). The ledger is data: each test that refuses a ledger
names the problem line that it expects.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import baseline, ledger, ledger_proofs, ledger_rows, privacy, tree, treefiles
from jacked.testdiet.model import VERDICTS
from jacked.testdiet.privacy import Machine
from tests._testdiet import (
    copy_shape,
    git,
    hermetic_git,
    make_case,
    make_repo,
    repo_shape,
    skip_or_fail_in_ci,
    store_run,
)

GATE = "e5" * 32
RUN_FOLDER = "docs/test-diet/2026-11-27-trim"
FAKE_MACHINE = Machine(host="box7.example", login="zed9", home="/home/zed9")
#: The real function, kept before the autouse fixture replaces it.
_REAL_MACHINE_VALUES = privacy.machine_values

FILES = {
    "src/calc.py": b"def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
    "tests/test_calc.py": (b"from src.calc import add, sub\n\n\ndef test_adds():\n    assert add(1, 2) == 3\n\n\n"
                           b"def test_subtracts():\n    assert sub(3, 2) == 1\n\n\n"
                           b"def test_flaky():\n    assert add(0, 0) == 0\n"),
    "tests/test_keep.py": (b"from src.calc import add\n\n\ndef test_adds_again():\n    assert add(2, 2) == 4\n\n\n"
                           b"def test_skipped_keeper():\n    pass\n"),
    "tests/test_shape.py": b"def test_shape_one():\n    assert True\n",
    "tests/test_old.py": (b"import pytest\n\nlegacy = pytest.importorskip(\"src.legacy\")\n\n\n"
                          b"def test_old():\n    assert legacy.old_func() == 1\n"),
}
SUBJECT = "tests/test_calc.py::test_adds"
KEEPER = "tests/test_keep.py::test_adds_again"
OLD = "tests/test_old.py::test_old"
BASE_TESTS = [
    (SUBJECT, "tests/test_calc.py", "passed"),
    ("tests/test_calc.py::test_subtracts", "tests/test_calc.py", "passed"),
    ("tests/test_calc.py::test_flaky", "tests/test_calc.py", "flaky"),
    (KEEPER, "tests/test_keep.py", "passed"),
    ("tests/test_keep.py::test_skipped_keeper", "tests/test_keep.py", "skipped"),
    ("tests/test_shape.py::test_shape_one", "tests/test_shape.py", "passed"),
    (OLD, "tests/test_old.py", "skipped"),
]


@pytest.fixture(autouse=True)
def _fixed_machine(monkeypatch):
    """The private values of a fake machine, so no result depends on the host that runs the test."""
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


@dataclass
class World:
    repo: Path
    top: Path
    store: Path
    ledger_dir: Path
    base_commit: str
    base_tree: str
    baseline: str
    place: ledger.LedgerPlace


def _write(repo: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def commit_all(repo: Path, message: str) -> tuple[str, str]:
    """Commit every change of ``repo`` and return (commit, tree)."""
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    commit, tree_hash = git(repo, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    return commit, tree_hash


def blob(repo: Path, tree_or_commit: str, path: str) -> str:
    return git(repo, "rev-parse", f"{tree_or_commit}:{path}")


def cases(states: dict[str, str] | None = None):
    states = states or {}
    return [make_case(test_id, file, 1.0, states.get(test_id, state)) for test_id, file, state in BASE_TESTS]


def record(world: World, when: str, *, exit_code: int | None = 0, tests="base", **kw) -> str:
    """Store one run of the gate. ``tests`` "base" gives the tests of the baseline; None gives no tests file."""
    kw.setdefault("tree", world.base_tree)
    kw.setdefault("commit", world.base_commit)
    kw.setdefault("command_sha", GATE)
    return store_run(world.store, when, exit_code=exit_code, tests=cases() if tests == "base" else tests, **kw)


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    return make_world(tmp_path, monkeypatch)


def make_world(tmp_path: Path, monkeypatch) -> World:
    """The sample repository at its base commit, its store, the run folder and a green baseline run.

    tests/unit/test_testdiet_collect.py builds its world with it too. Each session builds the world one time
    (``repo_shape``), and each test gets a copy of it in ``tmp_path``.
    """
    if shutil.which("git") is None:
        skip_or_fail_in_ci("the ledger tests drive the real git binary")
    hermetic_git(tmp_path, monkeypatch)
    folder, (base_commit, base_tree, baseline) = repo_shape("world", _build_world)
    top = tree.work_tree_top(copy_shape(folder, tmp_path / "repo"))
    store = tree.store_dir(top)
    ledger_dir = top / RUN_FOLDER
    return World(repo=top, top=top, store=store, ledger_dir=ledger_dir, base_commit=base_commit,
                 base_tree=base_tree, baseline=baseline,
                 place=ledger.LedgerPlace(store=store, ledger_dir=ledger_dir, top=top))


def _build_world(path: Path) -> tuple[str, str, str]:
    """Build the world in ``path``, and return its base commit, its base tree and the ID of its baseline run."""
    repo = make_repo(path)
    _write(repo, {**FILES, "src/legacy.py": b"def old_func():\n    return 1\n"})
    commit_all(repo, "the sample project")
    git(repo, "rm", "-q", "src/legacy.py")
    base_commit, base_tree = commit_all(repo, "remove legacy")
    top = tree.work_tree_top(repo)
    (top / RUN_FOLDER).mkdir(parents=True)
    baseline = store_run(tree.store_dir(top), "20261126T090000", exit_code=0, tests=cases(), tree=base_tree,
                         commit=base_commit, command_sha=GATE)
    return base_commit, base_tree, baseline


@pytest.fixture
def store(world):
    return world


@pytest.fixture
def repo(world):
    return world


def make_row(key: str, test_id: str, mark: str = "delete", kind: str | None = "covered", **over) -> dict:
    row = {"key": key, "id": test_id, "mark": mark, "kind": kind, "area": None, "batch": None, "status": "planned",
           **{name: f"the {name} text of the row" for name in ledger.EVIDENCE},
           "dead_target": None, "keeper": None, "renamed_to": [], "protected": None, "proof": None,
           "tier_runner": None, "tier_cadence": None}
    row.update(over)
    return row


def make_ledger(world: World | None, rows: list[dict], *, evidence: bool = True, **fields) -> dict:
    """A ledger of ``rows``. With a world, the baseline evidence is written and committed as ``ids`` writes it.

    The evidence comes from ``baseline.write_evidence``, the writer of ``ids`` and of ``ledger baseline``, when a
    row needs the baseline and the baseline run proves the base tree. Else the run folder of HEAD holds none.
    ``evidence`` False writes none: a test of the real flow lets ``ids`` write it.
    """
    data = {"version": 1, "scope": "full", "base_tree": world.base_tree if world else "ab" * 20,
            "gate_command_sha": GATE, "baseline_run": world.baseline if world else None, "id_command_sha": None,
            "coverage": None, "areas": {}, "failing_sets": [], "batches": {}, "rows": rows}
    data.update(fields)
    if evidence and world is not None and world.ledger_dir.is_relative_to(world.top):
        commit_evidence(world, data)
    return data


def commit_evidence(world: World, data: dict) -> str | None:
    """Write and commit the baseline evidence of ``data`` (or remove a stale one); None, or the line of the writer."""
    path = world.ledger_dir / "baseline.json"
    rel = path.relative_to(world.top).as_posix()
    _, line = baseline.write_evidence(baseline.EvidencePlace(world.store, world.top, rel.rsplit("/", 1)[0]), data) \
        if baseline.needs_evidence(data) else (False, "no row needs the baseline")
    if line is None:
        git(world.top, "add", "--", rel)
    elif path.exists():
        git(world.top, "rm", "-q", "--", rel)
    else:
        return line
    git(world.top, "commit", "-q", "--allow-empty", "-m", "the baseline evidence", "--", rel)
    return line


def prove(world: World, row: dict, *, method: str = "defect", blobs: dict | None = None,
          patch: bytes = b"--- a/src/calc.py\n+++ b/src/calc.py\n", tree_value: str | None = None,
          **results) -> dict:
    """Give ``row`` a proof whose patch file, digest and blobs are right for the tree ``tree_value``.

    The patch file is committed alone, as the skill commits it before each verify: verify reads it from HEAD (R5-6).
    """
    key = row["key"]
    path = world.ledger_dir / "proofs" / f"{key}.patch"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(patch)
    if path.is_relative_to(world.top):
        rel = path.relative_to(world.top).as_posix()
        git(world.top, "add", "--", rel)
        git(world.top, "commit", "-q", "--allow-empty", "-m", f"the proof patch of {key}", "--", rel)
    at = tree_value or world.base_tree
    if blobs is None:
        blobs = {"subject": {"path": row["id"].split("::")[0], "blob": blob(world.repo, at, row["id"].split("::")[0])}}
        if row.get("keeper"):
            keeper_file = row["keeper"].split("::")[0]
            blobs["keeper"] = {"path": keeper_file, "blob": blob(world.repo, at, keeper_file)}
    proof = {"method": method, "patch": f"proofs/{key}.patch", "patch_sha": hashlib.sha256(patch).hexdigest(),
             "row_digest": ledger.row_digest(row), "blobs": blobs, "subject": None, "keeper": None,
             "after": None, "rest": None, "ran_at": "2026-11-27T10:00:00+00:00"}
    if row["mark"] in ("speed", "fix", "consolidate") and row["status"] != "proposed":
        proof["commits"] = {"subject": world.base_commit, "after": world.base_commit}
    else:
        proof["commit"] = world.base_commit
    proof.update(results)
    row["proof"] = proof
    return row


def covered_row(world: World, key: str = "R001", **over) -> dict:
    row = make_row(key, SUBJECT, kind="covered", keeper=KEEPER, **over)
    return prove(world, row, subject="failed", keeper="failed")


def dead_row(world: World, form: str = "skip", key: str = "R002") -> dict:
    row = make_row(key, OLD, kind="dead-target", dead_target=form)
    return prove(world, row, method="unskip", subject="failed")


def texts(problems, row: str | None = "any") -> list[str]:
    return [p.text for p in problems if row == "any" or p.row == row]


def has(problems, row: str | None, fragment: str) -> bool:
    return any(fragment in text for text in texts(problems, row))


# --------------------------------------------------------------------------- evidence and keys


@pytest.mark.parametrize("field", ledger.EVIDENCE)
@pytest.mark.parametrize("value", [None, "", " \t\n"])
def test_a_delete_row_with_one_missing_or_blank_evidence_field_is_refused(field, value):
    row = make_row("R001", SUBJECT, keeper=KEEPER, **{field: value})
    problems = ledger_rows.static_problems(make_ledger(None, [row]), Path("/x"))
    assert texts(problems, "R001") == [f"the evidence field {field} is empty"]


def test_a_delete_row_with_no_kind_is_refused():
    problems = ledger_rows.static_problems(make_ledger(None, [make_row("R001", SUBJECT, kind=None)]), Path("/x"))
    assert "a delete row needs a kind" in texts(problems, "R001")


def test_a_consolidate_row_needs_a_keeper_or_a_new_id():
    row = make_row("R001", SUBJECT, mark="consolidate", kind="shape")
    problems = ledger_rows.static_problems(make_ledger(None, [row]), Path("/x"))
    assert "a consolidate row needs a keeper or a renamed_to that is not empty" in texts(problems, "R001")
    row["renamed_to"] = ["tests/test_calc.py::test_adds_all"]
    assert ledger_rows.static_problems(make_ledger(None, [row]), Path("/x")) == []


def test_a_covered_delete_with_no_keeper_is_refused(store):
    problems = ledger.verify_ledger(make_ledger(store, [make_row("R001", SUBJECT, kind="covered")]), store.place)
    assert "a covered row needs a keeper" in texts(problems, "R001")


def test_two_rows_with_one_key_are_refused_and_two_cuts_of_one_test_are_not():
    rows = [make_row("R001", SUBJECT, keeper=KEEPER), make_row("R001", "tests/test_calc.py::test_subtracts",
                                                               keeper=KEEPER)]
    assert "two rows have the key R001" in texts(ledger_rows.static_problems(make_ledger(None, rows), Path("/x")))
    # R5-2: two cut rows of one ID are no static problem (ruling 52, and the batch accounting gives each one test).
    rows = [make_row("R001", SUBJECT, keeper=KEEPER), make_row("R002", SUBJECT, mark="consolidate", keeper=KEEPER)]
    problems = ledger_rows.static_problems(make_ledger(None, rows), Path("/x"))
    assert not [text for text in texts(problems) if "cut the test" in text]


def test_a_key_with_a_newline_at_its_end_is_refused():
    for key in ("R001\n", "R01", "r001", "R001x", 7):
        problems = ledger_rows.static_problems(make_ledger(None, [make_row(key, SUBJECT, keeper=KEEPER)]), Path("/x"))
        assert any("the key is not R and three digits or more" in t for t in texts(problems)), key


def test_an_unknown_mark_kind_status_or_method_is_refused():
    rows = [make_row("R001", SUBJECT, mark="trim"), make_row("R002", SUBJECT, mark="retain", kind="old"),
            make_row("R003", KEEPER, mark="retain", kind=None, status="done"),
            make_row("R004", OLD, mark="retain", kind=None, proof={"method": "guess"})]
    problems = ledger_rows.static_problems(make_ledger(None, rows), Path("/x"))
    assert "the mark trim is not known" in texts(problems, "R001")
    assert "the kind old is not known" in texts(problems, "R002")
    assert "the status done is not known" in texts(problems, "R003")
    assert "the proof method guess is not known" in texts(problems, "R004")


def test_an_unknown_field_of_the_ledger_a_row_or_a_proof_is_refused():
    row = make_row("R001", SUBJECT, mark="retain", kind=None, protcted="secrets")
    problems = ledger_rows.static_problems(make_ledger(None, [row], extra=1), Path("/x"))
    assert "the field extra is not a field of a ledger" in texts(problems, None)
    assert "the field protcted is not a field of a row" in texts(problems, "R001")


def test_the_field_lists_are_exported_and_hold_each_field_of_the_brief():
    assert set(ledger.EVIDENCE) <= set(ledger.ROW_FIELDS)
    assert {"key", "id", "mark", "kind", "area", "batch", "status", "dead_target", "keeper", "renamed_to",
            "protected", "proof", "tier_runner", "tier_cadence"} <= set(ledger.ROW_FIELDS)
    assert {"version", "scope", "base_tree", "gate_command_sha", "baseline_run", "baseline_sha", "id_command_sha",
            "coverage", "areas", "failing_sets", "batches", "rows"} == set(ledger.LEDGER_FIELDS)
    assert {"method", "patch", "patch_sha", "row_digest", "commit", "commits", "blobs", "subject", "keeper",
            "after", "rest", "ran_at"} == set(ledger.PROOF_FIELDS)
    assert ledger.CUT_KINDS == ("dead-target", "the-past", "shape", "duplicate", "covered", "test")


def test_a_row_of_the_wrong_type_is_a_problem_and_never_an_error():
    rows = [["not", "a", "row"], make_row("R002", ["a list"], keeper=KEEPER), make_row("R003", KEEPER, batch=True),
            make_row("R004", KEEPER, mark="retain", kind=None, renamed_to="tests/x.py::t")]
    problems = ledger_rows.static_problems(make_ledger(None, rows), Path("/x"))
    assert "the row is not a JSON object" in texts(problems, "row 1")
    assert "the field id is not a test ID" in texts(problems, "R002")
    assert "the field batch is not a batch number" in texts(problems, "R003")
    assert "renamed_to is not a list of test IDs" in texts(problems, "R004")
    for bad in (None, [], "text", {"rows": 3}):
        assert ledger_rows.static_problems(bad if isinstance(bad, dict) else {"rows": bad}, Path("/x"))


def test_a_tier_row_needs_a_runner_and_a_cadence(store):
    row = make_row("R001", SUBJECT, mark="tier", kind=None, tier_runner=" ", tier_cadence=None)
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert texts(problems, "R001") == ["a tier row needs tier_runner and tier_cadence"]
    row.update(tier_runner="nightly job", tier_cadence="each night")
    assert ledger.verify_ledger(make_ledger(store, [row]), store.place) == []


def merge_line(new: str, count: int = 2) -> str:
    """The line of ruling 46 for a row of a mark that is not consolidate in a merge of ``count`` rows."""
    return (f"the row is a part of a merge: {count} rows name the new ID {new} in renamed_to, and a merge is a cut, "
            "so only consolidate rows can merge tests")


@pytest.mark.parametrize("mark", ["retain", "speed", "fix", "tier", "delete"])
def test_a_row_that_is_not_consolidate_in_a_merge_is_refused(mark):
    # Ruling 46: two rows that name one new ID merge tests, and a merge is a cut. At 101132cf two speed rows (or any
    # mark that is not a cut) could merge two tests with no problem; only a consolidate row has the cut gates.
    new = "tests/test_calc.py::test_adds[small]"
    extra = {"tier_runner": "nightly job", "tier_cadence": "each night"} if mark == "tier" else {}
    kind = "covered" if mark == "delete" else None
    rows = [make_row("R001", SUBJECT, mark=mark, kind=kind, renamed_to=[new], **extra),
            make_row("R002", "tests/test_calc.py::test_subtracts", mark="consolidate", kind="shape",
                     renamed_to=[new])]
    problems = ledger_rows.static_problems(make_ledger(None, rows), Path("/x"))
    assert merge_line(new) in texts(problems, "R001") and merge_line(new) not in texts(problems, "R002")
    rows[1] = make_row("R002", "tests/test_calc.py::test_subtracts", mark="retain", kind=None, renamed_to=[new])
    problems = ledger_rows.static_problems(make_ledger(None, rows), Path("/x"))
    assert merge_line(new) in texts(problems, "R001") and merge_line(new) in texts(problems, "R002")


def test_two_consolidate_rows_can_merge_and_one_row_can_split_for_each_mark():
    # Ruling 46: a merge of consolidate rows has the cut gates; a split (one row, many new IDs) is no merge.
    new = "tests/test_calc.py::test_adds[small]"
    merge = [make_row(f"R00{i}", test_id, mark="consolidate", kind="shape", renamed_to=[new])
             for i, test_id in ((1, SUBJECT), (2, "tests/test_calc.py::test_subtracts"))]
    assert ledger_rows.static_problems(make_ledger(None, merge), Path("/x")) == []
    split = [make_row("R001", SUBJECT, mark="retain", kind=None, renamed_to=[new, f"{new}2"])]
    assert ledger_rows.static_problems(make_ledger(None, split), Path("/x")) == []


def test_a_file_in_two_areas_or_an_unknown_area_state_is_refused():
    areas = {"calc": {"files": ["tests/test_calc.py"], "state": "open"},
             "more": {"files": ["tests/test_calc.py", "../x.py"], "state": "half"}}
    problems = ledger_rows.static_problems(make_ledger(None, [], areas=areas), Path("/x"))
    assert "the file tests/test_calc.py is in two areas" in texts(problems, None)
    assert "the area state half is not open or done" in texts(problems, None)
    assert "the area file ../x.py is not a relative path in the work tree" in texts(problems, None)


def test_a_failing_set_with_an_unknown_verdict_or_a_brittle_one_with_no_row_is_refused():
    sets = [{"signature": "ab" * 32, "tests": [SUBJECT], "base": "failed", "verdict": "flaky", "row": None},
            {"signature": "cd" * 32, "tests": [SUBJECT], "base": "passed", "verdict": "brittle", "row": None},
            {"signature": "ef" * 32, "tests": [SUBJECT], "base": "passed", "verdict": "brittle", "row": "R009"}]
    problems = ledger_rows.static_problems(make_ledger(None, [], failing_sets=sets), Path("/x"))
    assert "the failing set verdict flaky is not known" in texts(problems, None)
    assert texts(problems, None).count("a brittle failing set names no fix row or cut row") == 2
    rows = [make_row("R009", SUBJECT, mark="fix", kind=None)]
    problems = ledger_rows.static_problems(make_ledger(None, rows, failing_sets=sets[2:]), Path("/x"))
    assert "a brittle failing set names no fix row or cut row" not in texts(problems, None)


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


#: The line of verify for a run folder of HEAD with no baseline evidence.
NO_EVIDENCE = (f"HEAD holds no {RUN_FOLDER}/baseline.json, the baseline evidence: write it with jacked tests ledger "
               "baseline <ledger> in the clone that recorded the baseline run, commit it with the ledger, then run "
               "ledger verify")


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


def test_a_proof_of_an_older_form_of_the_row_is_refused(store):
    row = covered_row(store)
    row["keeper"] = "tests/test_calc.py::test_subtracts"
    problems = ledger.verify_ledger(make_ledger(store, [row]), store.place)
    assert ("the proof belongs to an older form of the row (row_digest). Run the proof again."
            in texts(problems, "R001"))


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


def _link_or_skip(link: Path, target: Path) -> None:
    """Make a symbolic link. These tests are the only proof of the link rule (ruling 6), so CI never skips them."""
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        skip_or_fail_in_ci("this system cannot make a symbolic link")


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


def _ledger_commit(world: World, name: str = "ledger.json", text: bytes = b"{}\n") -> tuple[str, str]:
    _write(world.repo, {f"{RUN_FOLDER}/{name}": text})
    return commit_all(world.repo, f"ledger {name}")


def _tier(batch: int, key: str = "R001", status: str = "applied") -> dict:
    return make_row(key, SUBJECT, mark="tier", kind=None, batch=batch, status=status,
                    tier_runner="nightly job", tier_cadence="each night")


def _entry(before: str, after: str) -> dict:
    return {"before": before, "after": after, "before_ref": "20261127T100000000000Z-0a0b0c0d",
            "after_ref": "20261127T110000000000Z-0a0b0c0d"}


def with_history(world: World, value: dict) -> dict:
    """Give the after tree of each batch of ``value`` a ledger.json that holds the rows of ``value``.

    The real flow commits the rows of a batch with its edits, so the ledger in
    the after tree of a batch is the history of that batch
    (``batch_history.history_problems``). These tests build the chain by hand:
    the after tree of each entry becomes that tree with this ledger in the run
    folder. Only a run file differs, so each link of the chain still holds.
    """
    data = (json.dumps(value, indent=1, sort_keys=True) + "\n").encode("ascii")
    run = functools.partial(subprocess.run, check=True, capture_output=True)
    blob_id = run(["git", "-C", str(world.repo), "hash-object", "-w", "--stdin"], input=data).stdout.decode().strip()
    index = {**os.environ, "GIT_INDEX_FILE": str(world.top.parent / "history.index")}
    for entry in (value.get("batches") or {}).values():
        for args in (["read-tree", entry["after"]],
                     ["update-index", "--add", "--cacheinfo", f"100644,{blob_id},{RUN_FOLDER}/ledger.json"]):
            run(["git", "-C", str(world.repo), *args], env=index)
        entry["after"] = run(["git", "-C", str(world.repo), "write-tree"], env=index).stdout.decode().strip()
    return value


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


def _speed_chain(world: World) -> tuple[dict, str, str, str, str]:
    before_commit, before = _ledger_commit(world)
    old_blob = blob(world.repo, before, "tests/test_calc.py")
    _write(world.repo, {"tests/test_calc.py": FILES["tests/test_calc.py"] + b"\n# faster\n"})
    mid_blob = git(world.repo, "hash-object", "-w", "tests/test_calc.py")
    _write(world.repo, {"tests/test_calc.py": FILES["tests/test_calc.py"] + b"\n# fastest\n"})
    after_commit, after = commit_all(world.repo, "batch 1: speed")
    row = make_row("R001", SUBJECT, mark="speed", kind=None, batch=1, status="applied")
    prove(world, row, subject="failed", after="failed",
          blobs={"subject": {"path": "tests/test_calc.py", "blob": old_blob},
                 "after": {"path": "tests/test_calc.py", "blob": blob(world.repo, after, "tests/test_calc.py")}})
    row["proof"]["commits"] = {"subject": before_commit, "after": after_commit}
    return with_history(world, make_ledger(world, [row], batches={"1": _entry(before, after)})), old_blob, mid_blob, before, after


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


def _write_ledger(world: World, data: dict) -> Path:
    ledger.save_ledger(world.top, (*RUN_FOLDER.split("/"), "ledger.json"), data)
    return world.ledger_dir / "ledger.json"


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
    with pytest.raises(ledger.MissingObject):
        ledger.outside_paths(repo.top, RUN_FOLDER, repo.base_tree, "ab" * 20)
    assert not issubclass(tree.GitTimeout, ledger.MissingObject)
    monkeypatch.setattr(tree, "changed_paths", _time_out)
    with pytest.raises(tree.GitTimeout):
        ledger.outside_paths(repo.top, RUN_FOLDER, repo.base_tree, repo.base_tree)
