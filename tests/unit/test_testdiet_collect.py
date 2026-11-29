"""Tests for collect and the ID check of a batch: ``jacked tests collect`` and ``jacked tests ids``.

Each test that runs git builds a real repository (the ``world`` of the ledger
tests) and a real history store. The list command of a collect test is a
small Python program that lists the test functions of the tree, so the IDs
follow the commits of the test. The tests that read real runner output use
the captured reports and listings of tests/fixtures/testdiet.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import (
    history,
    ids,
    privacy,
    record,
    store,
    tree,
)
from jacked.testdiet.junit import read_junit
from jacked.testdiet.idset import IdSet, Sides, id_set
from jacked.testdiet.ledger_model import file_of
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import reconcile
from tests._testdiet_captures import PRINT, Step, captured, live_mismatches, stale_scenarios
from tests._testdiet import (
    REPORT_ROOT,
    fixture_project,
    fixture_reports,
    git,
    make_case,
    store_run,
)
from tests.unit.test_testdiet_ledger import (
    BASE_TESTS,
    FAKE_MACHINE,
    FILES,
    GATE,
    KEEPER,
    World,
    commit_all,
    make_ledger,
    make_row,
    make_world,
)

#: A list command for the sample tree: one ``path::name`` line for each test function, then a summary.
LISTER = ("import pathlib, re, sys\n"
          "for path in sorted(pathlib.Path('tests').glob('test_*.py')):\n"
          "    for name in re.findall(r'^def (test_\\w+)', path.read_text(), re.M):\n"
          "        print(f'{path.as_posix()}::{name}')\n"
          "print()\n"
          "print('tests collected')\n"
          "sys.exit(int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 0)\n")
BASE_IDS = frozenset(test_id for test_id, _, _ in BASE_TESTS)
SUBTRACTS = "tests/test_calc.py::test_subtracts"
SHAPE = "tests/test_shape.py::test_shape_one"
NEW = "tests/test_calc.py::test_math"
LIST_SHA = "f0" * 32


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    """The sample repository of the ledger tests: the base commit, the store, the run folder and the baseline."""
    return make_world(tmp_path, monkeypatch)


@pytest.fixture
def repo(world) -> World:
    return world


@pytest.fixture(autouse=True)
def _fixed_machine(monkeypatch):
    """The private values of a fake machine, so no line depends on the host that runs the test."""
    monkeypatch.setattr(privacy, "machine_values", lambda: FAKE_MACHINE)


def lister(*extra: str) -> list[str]:
    return [sys.executable, "-c", LISTER, *extra]


def invoke(*args: str):
    return CliRunner().invoke(main, ["tests", *args], catch_exceptions=False)


def collect_id(*argv: str) -> str:
    """Run ``jacked tests collect --runner pytest`` in the current folder and return the collection ID.

    With no ``argv`` (the default ``lister()``) in the clean top folder of a work tree, it writes the
    record of collect straight into the store (``_listing_record``): most tests need only the record of a
    collection. test_the_direct_record_of_the_lister_is_the_record_of_collect proves that the two are equal.
    """
    if not argv:
        found = _listing_record(Path.cwd())
        if found is not None:
            return found
    result = invoke("collect", "--runner", "pytest", "--", *(argv or lister()))
    assert result.exit_code == 0, result.stderr
    return result.stdout.splitlines()[-1]


def _listing_record(cwd: Path) -> str | None:
    """Write the collection that ``collect`` writes for ``lister()`` in ``cwd``, and return its ID.

    None when ``cwd`` is not the top folder of the work tree or the tree has changes that are not committed:
    then ``collect_id`` runs the real command, with its own checks and lines.
    """
    top = tree.work_tree_top(cwd)
    if Path(os.path.realpath(cwd)) != Path(os.path.realpath(top)) or git(top, "status", "--porcelain",
                                                                             "--untracked-files=all"):
        return None
    commit, tree_hash = git(top, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    found = []
    for path in sorted((top / "tests").glob("test_*.py")):  # the lines that LISTER prints
        found += [f"tests/{path.name}::{name}" for name in re.findall(r"^def (test_\w+)", path.read_text(), re.M)]
    collection = store.Collection(id=history.new_run_id(), created=record.now_utc(), runner="pytest", folder=".",
                                  command_sha=tree.command_sha(lister(), folder="."),
                                  tree=TreeId(commit=commit, tree=tree_hash, clean=True), ids=tuple(sorted(found)))
    store.write_collection(tree.store_dir(top), collection)
    return collection.id


def side(world: World, test_ids, *, tree_hash: str | None = None, states=None, folder: str = ".",
         runner: str = "pytest") -> IdSet:
    """One side with the tests ``test_ids``: an ID that is in it two times is two tests (ruling 38)."""
    files = {file_of("pytest", test_id) for test_id in test_ids} - {None}
    return IdSet(ids=Counter(test_ids), tree=TreeId(commit=world.base_commit, tree=tree_hash or world.base_tree,
                                                      clean=True),
                 command_sha=LIST_SHA, states=states, files=frozenset(files), folder=folder, runner=runner)


def check(world: World, before, after, rows, batch: int = 1, **fields):
    """``reconcile`` of two ID sets on the base tree (no file is deleted), with ``rows``."""
    return reconcile(Sides(side(world, before), side(world, after)), make_ledger(world, rows, **fields), batch,
                     world.place)


def applied(key: str, test_id: str, mark: str = "delete", kind: str | None = "covered", batch: int = 1, **over):
    over.setdefault("keeper", KEEPER if kind in ("covered", "duplicate") else None)
    return make_row(key, test_id, mark, kind, status="applied", batch=batch, **over)


def texts(problems, row="any") -> list[str]:
    return [p.text for p in problems if row == "any" or p.row == row]


def has(problems, row, fragment: str) -> bool:
    return any(fragment in text for text in texts(problems, row))


# --------------------------------------------------------------------------- collect


@pytest.fixture
def here(world, monkeypatch) -> World:
    monkeypatch.chdir(world.top)
    return world


# --------------------------------------------------------------------------- reconcile: the test IDs


def static_merge_line(new: str, count: int = 2) -> str:
    return (f"the row is a part of a merge: {count} rows name the new ID {new} in renamed_to, and a merge is a cut, "
            "so only consolidate rows can merge tests")


# --------------------------------------------------------------------------- reconcile: the trees


def commit_without(world: World, *paths: str) -> TreeId:
    for path in paths:
        git(world.repo, "rm", "-q", "-r", path)
    commit, tree_hash = commit_all(world.repo, "the batch")
    return TreeId(commit=commit, tree=tree_hash, clean=True)


def pytest_in_source(path: str, shown: str = "test_*.py *_test.py of the pytest default") -> str:
    """The ruling-41 line of a deleted .py file of pytest tests that no python_files pattern names."""
    return (f"batch 1 deletes {path}, a file of pytest tests that no python_files pattern names ({shown}): its tests "
            "are in-source unit tests, so it holds production code, and a batch edits it and never deletes it")


IN_SOURCE = ("a file whose tests are in-source unit tests: it holds production code, so a batch edits it and never "
             "deletes it")


def _deletion(world: World, files: dict[str, bytes], cases, gone: str, runner: str):
    """Commit ``files``, record a run of ``cases`` (the baseline too), delete ``gone``, and reconcile the batch.

    Each test of the deleted file has an applied delete row of kind the-past.
    """
    for name, data in files.items():
        (world.top / name).parent.mkdir(parents=True, exist_ok=True)
        (world.top / name).write_bytes(data)
    commit, tree_hash = commit_all(world.repo, "the files of the batch")
    before = store_run(world.store, "20261127T100000", exit_code=0, tests=list(cases), tree=tree_hash, commit=commit,
                       command_sha=GATE, runner=runner)
    after_tree = commit_without(world, gone)
    kept = [case for case in cases if case.file != gone]
    after = store_run(world.store, "20261127T110000", exit_code=0, tests=kept, tree=after_tree.tree,
                      commit=after_tree.commit, command_sha=GATE, runner=runner)
    rows = [applied(f"R{n:03d}", case.id, kind="the-past", keeper=None)
            for n, case in enumerate((c for c in cases if c.file == gone), 1)]
    ledger = make_ledger(world, rows, base_tree=tree_hash, baseline_run=before)
    if runner in ids.RUN_OMITS_IGNORED:  # ruling 42: collection refs only; the baseline run names the files
        at = TreeId(commit=commit, tree=tree_hash, clean=True)
        sides = Sides(id_set(world.store, _collection(world, at, [case.id for case in cases], runner)),
                      id_set(world.store, _collection(world, after_tree, [case.id for case in kept], runner)))
    else:
        sides = Sides(id_set(world.store, before), id_set(world.store, after))
    return reconcile(sides, ledger, 1, world.place)


#: The configs of the real-pytest check, each with python_files = check_*.py tests.py (setup.cfg: a pattern with a /).
_REAL_CONFIGS = {
    "pytest.ini": b"[pytest]\npython_files = check_*.py tests.py\n",
    "pytest.toml": b"[pytest]\npython_files = [\"check_*.py\", \"tests.py\"]\n",
    "pyproject.toml": b"[tool.pytest.ini_options]\npython_files = \"check_*.py tests.py\"\n",
    "tox.ini": b"[pytest]\npython_files = check_*.py tests.py\n",
    "setup.cfg": b"[tool:pytest]\npython_files = suite/check_*.py tests.py\n",
    # The files that the pinned pytest reads and that the ruling's list did not name (my labelled extension).
    ".pytest.ini": b"[pytest]\npython_files = check_*.py tests.py\n",
    ".pytest.toml": b"[pytest]\npython_files = [\"check_*.py\", \"tests.py\"]\n",
    "pyproject.toml-native": b"[tool.pytest]\npython_files = [\"check_*.py\", \"tests.py\"]\n",
    # Round 3: the INI rules of iniconfig, which pytest uses. An inline comment stays in the value, so shlex makes
    # "#" and "tests.py" two more patterns (a reader that strips the comment collects no tests.py).
    "pytest.ini-inline-hash": b"[pytest]\npython_files = check_*.py  # tests.py\n",
    "pytest.ini-inline-semicolon": b"[pytest]\npython_files = check_*.py ; tests.py\n",
    # A comment line in a continuation is no part of the value.
    "pytest.ini-continuation-comment": b"[pytest]\npython_files =\n    check_*.py\n    # tests.py\n",
    # iniconfig merges no [DEFAULT] section into [pytest] (configparser does): the pytest default applies.
    "pytest.ini-default-section": b"[DEFAULT]\npython_files = check_*.py\n\n[pytest]\nxfail_strict = true\n",
    # pytest reads [tool:pytest] first, so a plain [pytest] beside it is not an error.
    "setup.cfg-both-sections": b"[tool:pytest]\npython_files = check_*.py tests.py\n\n[pytest]\npython_files = x\n",
    # An empty [tool.pytest.ini_options] beside [tool.pytest] is not "both" for pytest.
    "pyproject.toml-native-empty-ini": (b"[tool.pytest]\npython_files = [\"check_*.py\", \"tests.py\"]\n\n"
                                        b"[tool.pytest.ini_options]\n"),
    # R4-6: a pattern with "/" matches the absolute path in pytest (fnmatch_ex), so it can name the folder of the
    # checkout above the top ("repo", the folder of the sample repository).
    "pytest.ini-checkout-folder": b"[pytest]\npython_files = repo/proj/suite/check_*.py tests.py\n",
    "none": None,
}

#: Configs that pytest refuses: the rule gives the default and says that the file cannot be read.
_REFUSED_CONFIGS = {
    "pytest.toml-text": b"[pytest]\npython_files = \"check_*.py\"\n",
    "setup.cfg-plain-section": b"[pytest]\npython_files = check_*.py\n",
    "pytest.ini-two-names": b"[pytest]\npython_files = check_*.py\npython_files = tests.py\n",
    "pyproject.toml-both": (b"[tool.pytest]\npython_files = [\"check_*.py\"]\n\n"
                            b"[tool.pytest.ini_options]\npython_files = \"tests.py\"\n"),
    "pytest.ini-open-quote": b"[pytest]\npython_files = \"check_*.py\n",
    # R3-6, the reviewer's probes: a value that pytest 9.0.3 cannot read as a table makes it stop.
    "pytest.toml-not-a-table": b"pytest = 5\n",
    "pyproject.toml-tool-text": b"tool = 'x'\n",
    "pyproject.toml-tool-pytest-text": b"[tool]\npytest = 'x'\n",
    "pyproject.toml-ini-options-list": b"[tool.pytest]\nini_options = [1]\n",
    "pyproject.toml-native-number": b"[tool.pytest]\npython_files = 5\n",
}


#: The files of the project of test_the_patterns_match_the_files_that_a_real_pytest_collects.
_REAL_NAMES = ["suite/check_a.py", "other/check_b.py", "app/tests.py", "suite/test_c.py", "lib/d_test.py",
               "src/calc.py", "src/models.py"]
_LIST_ARGS = ("--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:randomly")
#: The project of test_the_doctest_glob_of_addopts_names_the_file_that_a_real_pytest_collects.
_DOCTEST_PROJECT = {"proj/README.md": b"A guide.\n\n>>> 1 + 1\n2\n", "proj/notes.md": b"No doctest here.\n",
                    "proj/pytest.ini": b"[pytest]\naddopts = --doctest-glob='*.md'\n"}


def _config_project(config: str, refused: bool) -> dict[str, bytes]:
    """The files of the project ``proj`` of a config of ``_REAL_CONFIGS`` or ``_REFUSED_CONFIGS``."""
    if refused:
        return {"proj/tests/check_a.py": b"def test_a():\n    pass\n",
                f"proj/{config.split('-', 1)[0]}": _REFUSED_CONFIGS[config]}
    files = {f"proj/{name}": f"def test_{index}():\n    pass\n".encode() for index, name in enumerate(_REAL_NAMES)}
    if _REAL_CONFIGS[config] is not None:
        files[f"proj/{config.split('-', 1)[0]}"] = _REAL_CONFIGS[config]
    return files


#: The tree of the world (tests/unit/test_testdiet_ledger.py), for the captures of a gate in it.
_WORLD_FILES = {"README.md": b"sample\n", **FILES}
_TESTS_CONFIG = {"tests/pytest.ini": b"[pytest]\npython_files = test_*.py\n"}


def _replayed_listing(repo: World, name: str) -> list[str]:
    """The list command that prints the captured listing of the scenario ``name`` (one fixed path, so one command)."""
    (path, code), = captured("pytest_configs", name)
    (repo.top.parent / "captured.txt").write_bytes(path.read_bytes())
    return [*PRINT, str(repo.top.parent / "captured.txt"), str(code)]


def _gate_scenarios() -> dict[str, list[Step]]:
    """The gates of the world with a config in tests/, and of a gate in the folder sub with its rootdir there."""
    return {
        "world-config-below": [Step({**_WORLD_FILES, **_TESTS_CONFIG}, (*_LIST_ARGS, "tests"), "stdout")],
        "world-config-below-control": [Step({**_WORLD_FILES, **_TESTS_CONFIG}, _LIST_ARGS, "stdout")],
        "sub-gate-run": [Step(_SUB_GATE, (*_SUB_ARGS, "-q", "--junitxml={junit}", "tests"), "junit", "sub")],
        "sub-gate-list": [Step(_SUB_GATE, (*_SUB_ARGS, "--collect-only", "-q", "tests"), "stdout", "sub")],
        "sub-gate-new-file-run": [Step({**_SUB_GATE, **_NEW_FILE}, (*_SUB_ARGS, "-q", "--junitxml={junit}", "tests"),
                                       "junit", "sub")],
    }


def _config_scenarios() -> dict[str, list[Step]]:
    found = {f"real-{config}": [Step(_config_project(config, False), _LIST_ARGS, "stdout", "proj")]
             for config in _REAL_CONFIGS}
    found.update({f"refused-{config}": [Step(_config_project(config, True), _LIST_ARGS, "stdout", "proj")]
                  for config in _REFUSED_CONFIGS})
    found["doctest-glob-md"] = [Step(_DOCTEST_PROJECT, _LIST_ARGS, "stdout", "proj")]
    return found


def _collection(world: World, at: TreeId, test_ids, runner: str) -> str:
    """Write one collection of ``runner`` on the tree ``at`` straight into the store. Return its ID."""
    found = store.Collection(id=history.new_run_id(), created="2026-11-27T09:00:00+00:00", runner=runner,
                             folder=".", command_sha="9b" * 32, tree=at, ids=tuple(sorted(test_ids)))
    store.write_collection(world.store, found)
    return found.id


# --------------------------------------------------------------------------- ids: the command


def ledger_file(world: World) -> Path:
    return world.ledger_dir / "ledger.json"


def write_ledger(world: World, value: dict) -> Path:
    path = ledger_file(world)
    path.write_bytes((json.dumps(value, indent=1, sort_keys=True) + "\n").encode("ascii"))
    return path


def read_ledger(world: World) -> dict:
    return json.loads(ledger_file(world).read_bytes())


def start(world: World, rows, **fields) -> str:
    """Commit the ledger with ``rows`` and collect the before side of batch 1. Return the collection ID.

    The ledger has no baseline evidence: ``ids`` writes it at its first batch, as in a real run.
    """
    write_ledger(world, make_ledger(world, rows, evidence=False, **fields))
    commit_all(world.repo, "the ledger")
    return collect_id()


def apply_batch(world: World, number: int, edit) -> str:
    """Make one batch: ``edit`` changes the tree, each row of the batch becomes applied, commit, collect."""
    edit()
    value = read_ledger(world)
    for row in value["rows"]:
        if row["batch"] == number:
            row["status"] = "applied"
    write_ledger(world, value)
    commit_all(world.repo, f"batch {number}")
    return collect_id()


def drop_shape(world: World):
    return lambda: git(world.repo, "rm", "-q", "tests/test_shape.py")


def check_ids(before: str, after: str, path: Path, batch: int = 1):
    return invoke("ids", "--before", before, "--after", after, "--ledger", str(path), "--batch", str(batch))


def shape_row(batch: int = 1):
    return make_row("R001", SHAPE, kind="shape", batch=batch)


def _batch_1_done(world: World, rows=None) -> str:
    """Batch 1 passes ids, and the ledger with its entry is committed. Return the after ref of batch 1."""
    before = start(world, rows or [shape_row(), make_row("R002", SUBTRACTS, kind="shape", batch=2)])
    after = apply_batch(world, 1, drop_shape(world))
    result = check_ids(before, after, ledger_file(world))
    assert result.exit_code == 0, result.stderr
    commit_all(world.repo, "the ledger of batch 1")
    return after


def drop_subtracts(world: World):
    def edit():
        path = world.top / "tests" / "test_calc.py"
        path.write_bytes(path.read_bytes().replace(b"def test_subtracts():\n    assert sub(3, 2) == 1\n", b""))
    return edit


# --------------------------------------------------------------------------- R2-1: earlier batches are history

def _run_ref(world: World, when: str, at: TreeId, gone=frozenset(), **kw) -> str:
    tests = [make_case(test_id, file, 1.0, state) for test_id, file, state in BASE_TESTS if test_id not in gone]
    kw.setdefault("tests", tests)
    kw.setdefault("exit_code", 0)
    return store_run(world.store, when, tree=at.tree, commit=at.commit, command_sha="9a" * 32, **kw)


def _batch_with_run_refs(world: World) -> tuple[TreeId, TreeId]:
    write_ledger(world, make_ledger(world, [shape_row()]))
    commit, tree_hash = commit_all(world.repo, "the ledger")
    first = TreeId(commit=commit, tree=tree_hash, clean=True)
    drop_shape(world)()
    value = read_ledger(world)
    value["rows"][0]["status"] = "applied"
    write_ledger(world, value)
    commit, tree_hash = commit_all(world.repo, "batch 1")
    return first, TreeId(commit=commit, tree=tree_hash, clean=True)


def has_line(result, fragment: str) -> bool:
    return any(fragment in line for line in result.stderr.splitlines())


def _shapes_cases():
    """The cases of the captured pytest_shapes run, through the real reader (R2-16: no hand-built case)."""
    return read_junit(fixture_reports("pytest_shapes"), root=fixture_project("pytest_shapes"),
                      report_root=REPORT_ROOT).tests


# --------------------------------------------------------------------------- a pytest gate whose rootdir is a folder


_SUB_GATE = {"sub/pytest.ini": b"[pytest]\n",
             "sub/tests/test_x.py": (b"def test_a():\n    pass\n\n\nclass TestGroup:\n"
                                     b"    def test_b(self):\n        pass\n"),
             "sub/tests/test_y.py": b"import pytest\n\n\n@pytest.mark.parametrize('n', [1, 2])\n"
                                    b"def test_c(n):\n    pass\n"}
_SUB_ARGS = ("-p", "no:cacheprovider", "-p", "no:randomly")
_NEW_FILE = {"sub/tests/test_new.py": b"def test_n():\n    pass\n"}


# --------------------------------------------------------------------------- the captures

#: name: the steps of its capture (tests/fixtures/testdiet/capture_runs.py, the family pytest_configs). The tests of
#: the configs read the listing of a real pytest from the capture. test_the_captures_are_the_runs_of_these_configs
#: fails when a project or the pytest version is not the one of the capture, and the live test runs real pytest on
#: one config of each behavior.
CAPTURE_SCENARIOS = {**_config_scenarios(), **_gate_scenarios()}


def test_the_captures_are_the_runs_of_these_configs():
    assert stale_scenarios("pytest_configs", CAPTURE_SCENARIOS) == []


@pytest.mark.live_tool
@pytest.mark.parametrize("name", ["real-pytest.ini", "real-pytest.ini-inline-hash", "refused-pytest.toml-text",
                                  "doctest-glob-md"])
def test_live_real_pytest_gives_the_captured_listing(tmp_path, name):
    # The live contract test: one config of each behavior (python_files, an inline comment of iniconfig, a config
    # that pytest refuses, a doctest glob of addopts) runs real pytest, and its listing is the listing of the capture.
    assert live_mismatches("pytest_configs", CAPTURE_SCENARIOS, [name], tmp_path) == []
