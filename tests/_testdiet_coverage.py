"""The coverage world of the covdiff and report tests: the coverage sample project, its baseline and one batch.

``coverage_world`` builds the repository one time in a session (``repo_shape``) and gives each test a copy. The
base commit holds ``projects/pytest_coverage``. Then come the commits of the legal order: the ledger with planned
rows (the before tree of batch 1), the batch commit that removes ``tests/test_divide.py`` (the only test file of
``divide``) and applies the two cut rows, and the ledger with the entry of batch 1. So HEAD differs from the after
tree of batch 1 only in the run folder. The two Cobertura files are the real captures of
``tests/fixtures/testdiet/coverage`` (``capture.py coverage``): the before run and the after run of that batch.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from jacked.testdiet import tree
from jacked.testdiet.ledger_model import LedgerPlace
from tests._testdiet import git, hermetic_git, make_case, make_repo, repo_shape, shape_store, shape_top, store_run
from tests.unit.test_testdiet_ledger import make_row

HERE = Path(__file__).resolve().parent
PROJECT = HERE / "fixtures" / "testdiet" / "projects" / "pytest_coverage"
CAPTURES = HERE / "fixtures" / "testdiet" / "coverage"
BEFORE_XML = CAPTURES / "before.xml"
AFTER_XML = CAPTURES / "after.xml"
GATE = "e5" * 32
RUN_FOLDER = "docs/test-diet/2026-11-28-coverage"
DIVIDE = "tests/test_divide.py"
CALC_TESTS = "tests/test_calc.py"
#: The tests of the baseline run: (ID, file, seconds).
BASE_TESTS = (("tests/test_calc.py::test_add", CALC_TESTS, 1.0), ("tests/test_calc.py::test_subtract", CALC_TESTS, 2.0),
              ("tests/test_divide.py::test_divide", DIVIDE, 3.0),
              ("tests/test_divide.py::test_divide_by_zero", DIVIDE, 4.0))
#: The lines of src/calc.py that only the divide tests ran (the real captures).
LOST = [13, 14, 15, 16]
#: The files of the tree of the sample project (the base tree), for the rule tests on data.
TREE_FILES = frozenset({"README.md", "src/calc.py", "tests/conftest.py", CALC_TESTS, DIVIDE})


@dataclass(frozen=True)
class CoverageWorld:
    top: Path
    store: Path
    ledger_dir: Path
    base_commit: str
    base_tree: str
    after_commit: str
    after_tree: str
    baseline: str
    place: LedgerPlace

    @property
    def ledger_path(self) -> Path:
        return self.ledger_dir / "ledger.json"


def commit_all(repo: Path, message: str) -> tuple[str, str]:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    commit, tree_hash = git(repo, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    return commit, tree_hash


def coverage_ledger(base_tree: str, after_tree: str | None, baseline: str, *, before: str | None = None) -> dict:
    """The ledger of the coverage world: two covered cuts of batch 1, and no coverage block yet.

    With no ``after_tree``, the rows are planned and the ledger has no batch (the ledger of the before tree). With an
    ``after_tree``, the rows are applied in batch 1, and the entry of batch 1 is there when ``before`` is given.
    """
    status, batch = ("applied", 1) if after_tree else ("planned", None)
    rows = [make_row(f"R00{n}", test_id, keeper="tests/test_calc.py::test_add", status=status, batch=batch)
            for n, (test_id, _, _) in enumerate(BASE_TESTS[2:], start=1)]
    batches = {"1": {"before": before, "after": after_tree, "before_ref": baseline, "after_ref": baseline}} \
        if after_tree and before else {}
    return {"version": 1, "scope": "full", "base_tree": base_tree, "gate_command_sha": GATE, "baseline_run": baseline,
            "id_command_sha": None, "coverage": None, "areas": {}, "failing_sets": [], "batches": batches,
            "rows": rows}


def write_ledger(top: Path, value: dict) -> Path:
    path = top / RUN_FOLDER / "ledger.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, indent=1, sort_keys=True) + "\n").encode("ascii"))
    return path


def coverage_world(tmp_path: Path, monkeypatch) -> CoverageWorld:
    hermetic_git(tmp_path, monkeypatch)
    folder, (base_commit, base_tree, after_commit, after_tree, baseline) = repo_shape("coverage", _build)
    top = shape_top(folder, tmp_path / "repo")
    store = shape_store(top)
    ledger_dir = top / RUN_FOLDER
    monkeypatch.chdir(top)
    return CoverageWorld(top=top, store=store, ledger_dir=ledger_dir, base_commit=base_commit, base_tree=base_tree,
                         after_commit=after_commit, after_tree=after_tree, baseline=baseline,
                         place=LedgerPlace(store=store, ledger_dir=ledger_dir, top=top))


def _build(path: Path) -> list[str]:
    repo = make_repo(path)
    shutil.copytree(PROJECT, repo, dirs_exist_ok=True)
    base_commit, base_tree = commit_all(repo, "the coverage sample project")
    top = tree.work_tree_top(repo)
    baseline = store_run(tree.store_dir(top), "20261128T090000", exit_code=0, tree=base_tree, commit=base_commit,
                         command_sha=GATE, tests=[make_case(test_id, file, seconds)
                                                  for test_id, file, seconds in BASE_TESTS])
    # The legal order: the ledger with planned rows, then the batch commit with its rows applied, then the entry.
    write_ledger(top, coverage_ledger(base_tree, None, baseline))
    _, before_tree = commit_all(repo, "the ledger with planned rows")
    git(repo, "rm", "-q", DIVIDE)
    write_ledger(top, coverage_ledger(base_tree, "pending", baseline))
    after_commit, after_tree = commit_all(repo, "batch 1: remove the divide tests")
    write_ledger(top, coverage_ledger(base_tree, after_tree, baseline, before=before_tree))
    commit_all(repo, "the ledger of batch 1")
    return [base_commit, base_tree, after_commit, after_tree, baseline]


def final_gate(world: CoverageWorld, when: str = "20261128T100000", **over) -> str:
    """Store a run of the gate on HEAD: the tests of the after tree, each one second slower than in the baseline."""
    commit, tree_hash = git(world.top, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    tests = [make_case(test_id, file, seconds + 1.0) for test_id, file, seconds in BASE_TESTS[:2]]
    fields = {"tree": tree_hash, "commit": commit, "command_sha": GATE, "tests": tests, **over}
    return store_run(world.store, when, exit_code=0, **fields)
