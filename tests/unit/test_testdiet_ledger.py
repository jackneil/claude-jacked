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
from dataclasses import dataclass
from pathlib import Path

import pytest

from jacked.testdiet import baseline, ledger, ledger_rows, privacy, tree
from jacked.testdiet.privacy import Machine
from tests._testdiet import (
    git,
    hermetic_git,
    make_case,
    make_repo,
    repo_shape,
    shape_store,
    shape_top,
    skip_or_fail_in_ci,
    store_run,
)

GATE = "e5" * 32
RUN_FOLDER = "docs/test-diet/2026-11-27-trim"
FAKE_MACHINE = Machine(host="box7.example", login="zed9", home="/home/zed9")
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


#: The blob ID of each (full tree or commit hash, path) that ``blob`` read: a hash names fixed content.
_BLOBS: dict[tuple[str, str], str] = {}


def blob(repo: Path, tree_or_commit: str, path: str) -> str:
    """The blob ID of ``path`` in ``tree_or_commit``. For a full hash, the answer is kept for the process."""
    key = (tree_or_commit, path)
    if key in _BLOBS:
        return _BLOBS[key]
    found = git(repo, "rev-parse", f"{tree_or_commit}:{path}")
    if len(tree_or_commit) in (40, 64) and all(char in "0123456789abcdef" for char in tree_or_commit):
        _BLOBS[key] = found
    return found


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
    top = shape_top(folder, tmp_path / "repo")
    store = shape_store(top)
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


# --------------------------------------------------------------------------- the baseline


#: The line of verify for a run folder of HEAD with no baseline evidence.
NO_EVIDENCE = (f"HEAD holds no {RUN_FOLDER}/baseline.json, the baseline evidence: write it with jacked tests ledger "
               "baseline <ledger> in the clone that recorded the baseline run, commit it with the ledger, then run "
               "ledger verify")


# --------------------------------------------------------------------------- proofs


def _link_or_skip(link: Path, target: Path) -> None:
    """Make a symbolic link. These tests are the only proof of the link rule (ruling 6), so CI never skips them."""
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        skip_or_fail_in_ci("this system cannot make a symbolic link")


# --------------------------------------------------------------------------- the run folder and the chain


def _ledger_commit(world: World, name: str = "ledger.json", text: bytes = b"{}\n") -> tuple[str, str]:
    _write(world.repo, {f"{RUN_FOLDER}/{name}": text})
    return commit_all(world.repo, f"ledger {name}")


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


# --------------------------------------------------------------------------- the command


def _write_ledger(world: World, data: dict) -> Path:
    ledger.save_ledger(world.top, (*RUN_FOLDER.split("/"), "ledger.json"), data)
    return world.ledger_dir / "ledger.json"


@pytest.mark.parametrize("fields", [{"baseline_run": []}, {"baseline_run": {}},
                                    {"batches": {"1": {"before_ref": [], "after_ref": {}}}}],
                         ids=["list-run", "object-run", "list-refs"])
def test_verify_never_raises_on_a_ref_that_is_not_text(tmp_path, fields):
    # records_here reads only run IDs, so a value of another type never reaches a set.
    place = ledger.LedgerPlace(store=tmp_path / "store", ledger_dir=tmp_path, top=tmp_path)
    assert ledger.records_here(place, fields) is False
    assert ledger.verify_ledger({"version": 1, **fields}, place)
