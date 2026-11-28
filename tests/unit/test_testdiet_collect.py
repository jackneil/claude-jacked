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
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import (
    baseline,
    deletions,
    history,
    history_prune,
    ids,
    ledger,
    ledger_rows,
    listing,
    privacy,
    record,
    store,
    tree,
    treefiles,
)
from jacked.testdiet.junit import read_junit
from jacked.testdiet.idset import IdSet, RefError, Sides, id_set, side_files
from jacked.testdiet.ledger_model import Check, baseline_files, file_of, resolve_files
from jacked.testdiet.model import ListingError, TreeId, one_line
from jacked.testdiet.reconcile import reconcile
from tests._testdiet_captures import PRINT, REPLAY, Step, captured, live_mismatches, stale_scenarios
from tests._testdiet import (
    REPORT_ROOT,
    REPORTS,
    fixture_listing,
    fixture_project,
    fixture_reports,
    git,
    make_case,
    provenance,
    store_run,
    tree_of,
)
from tests.unit.test_testdiet_ledger import (
    BASE_TESTS,
    FAKE_MACHINE,
    FILES,
    GATE,
    KEEPER,
    OLD,
    RUN_FOLDER,
    SUBJECT,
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
#: The ledger of the sample run, as a path from the top.
SUBJECT_LEDGER = f"{RUN_FOLDER}/ledger.json"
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


# --------------------------------------------------------------------------- the line number of a listing error


@pytest.mark.parametrize("runner,text,line", [
    ("pytest", fixture_listing("pytest_import_error"), 3),
    ("go", "TestA\nTestB\n", 1),
    ("go", "ok  \texample.com/m\t0.1s\nTestA\nFAIL\texample.com/n\n", 3),
    ("vitest", "src/a.test.js > a\nError: no config\n", 2),
])
def test_a_listing_error_holds_its_line_number_and_no_text(runner, text, line):
    with pytest.raises(ListingError) as caught:
        listing.ids_from_listing(runner, text, root=Path(REPORT_ROOT))
    assert caught.value.line == line
    assert f"line {line}" in str(caught.value)
    assert "ImportError" not in str(caught.value) and "no config" not in str(caught.value)


# --------------------------------------------------------------------------- file_of


@pytest.mark.parametrize("capture,runner", [
    ("pytest", "pytest"), ("pytest_rerun", "pytest"), ("pytest_import_error", "pytest"), ("vitest", "vitest"),
    ("playwright", "playwright"), ("playwright_moved", "playwright"), ("jest", "jest"),
])
def test_file_of_gives_the_file_that_the_recorder_gives_for_each_case_of_a_real_report(capture, runner):
    data = read_junit(fixture_reports(capture), root=fixture_project(capture), report_root=REPORT_ROOT)
    assert data.tests
    for case in data.tests:
        assert file_of(runner, case.id) == case.file, case.id


@pytest.mark.parametrize("runner", ["pytest", "vitest", "playwright"])
def test_file_of_gives_the_file_of_each_id_of_a_real_listing(runner):
    files = {case.file for case in read_junit(fixture_reports(runner), root=fixture_project(runner),
                                              report_root=REPORT_ROOT).tests}
    listed = listing.ids_from_listing(runner, fixture_listing(runner), root=Path(REPORT_ROOT))
    assert listed and {file_of(runner, test_id) for test_id in listed} <= files


@pytest.mark.parametrize("runner", ["go", "nextest"])
def test_file_of_gives_none_for_go_and_nextest(runner):
    data = read_junit(fixture_reports(runner), root=fixture_project(runner), report_root=REPORT_ROOT)
    assert data.tests and all(file_of(runner, case.id) is None for case in data.tests)


def test_file_of_gives_none_for_an_id_whose_head_is_not_a_file_of_the_tree():
    assert file_of("pytest", "tests.test_sample.TestGroup::test_in_class") is None
    assert file_of("pytest", "../tests/test_a.py::t") is None
    assert file_of("vitest", "../src/a.test.js > a") is None
    assert file_of("jest", "group > a") is None
    assert file_of("playwright", "/abs/a.spec.js › a") is None
    assert file_of("unknown", "tests/test_a.py::t") is None


# --------------------------------------------------------------------------- collect


@pytest.fixture
def here(world, monkeypatch) -> World:
    monkeypatch.chdir(world.top)
    return world


def test_the_direct_record_of_the_lister_is_the_record_of_collect(repo, here):
    # collect_id() writes the record of the default lister straight into the store, so this pins it to the
    # record of the real command: each field but the ID and the time.
    real = invoke("collect", "--runner", "pytest", "--", *lister())
    assert real.exit_code == 0, real.stderr
    records = [store.read_collection(repo.store, ref) for ref in (real.stdout.splitlines()[-1], collect_id())]
    fields = [{k: v for k, v in vars(found).items() if k not in ("id", "created")} for found in records]
    assert fields[0] == fields[1] and len(fields[0]["ids"]) == len(BASE_IDS), fields


def test_collect_stores_the_ids_with_the_tree_the_folder_and_the_command(repo, here):
    result = invoke("collect", "--runner", "pytest", "--", *lister())
    assert result.exit_code == 0, result.stderr
    collection_id = result.stdout.splitlines()[-1]
    assert history.is_run_id(collection_id) and result.stdout.splitlines() == [collection_id]
    found = store.read_collection(repo.store, collection_id)
    assert set(found.ids) == BASE_IDS
    assert found.tree == tree_of(repo.top) and found.tree.clean and found.tree.tree == repo.base_tree
    assert (found.folder, found.runner) == (".", "pytest")
    assert found.command_sha == tree.command_sha(lister(), folder=".")
    folder = repo.store / "collections"
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [f"{collection_id}.ids.json.gz", f"{collection_id}.meta.json"])
    assert store.collection_ids(repo.store) == {collection_id}


# A list command that writes its PID (one atomic rename), then waits. The test stops it only by that PID.
_WAITER = ("import os, sys, time\n"
           "open(sys.argv[1] + '.tmp', 'w').write(str(os.getpid()))\n"
           "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
           "time.sleep(120)\n")
# collect in its own process, with the default handlers, as a shell starts it (not the handlers of nohup).
_COLLECT = ("import signal, sys\n"
            "from pathlib import Path\n"
            "for number in (signal.SIGTERM, signal.SIGHUP):\n"
            "    signal.signal(number, signal.SIG_DFL)\n"
            "from jacked.testdiet import collect\n"
            "sys.exit(collect.collect(sys.argv[1:], cwd=Path.cwd(), runner='pytest')[0])\n")
POSIX = pytest.mark.skipif(os.name == "nt", reason="SIGTERM and SIGHUP forwarding is POSIX only, as for the gate")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@POSIX
@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_a_stop_signal_to_collect_ends_the_list_command_and_stores_nothing(repo, tmp_path, name):
    # Quality F9, its signal half: the list command runs on the process path of the gate (process.Signals).
    number = getattr(signal, name)
    pid_file = tmp_path / "list.pid"
    proc = subprocess.Popen([sys.executable, "-c", _COLLECT, sys.executable, "-c", _WAITER, str(pid_file)],
                            cwd=repo.top, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    child = None
    try:
        deadline = time.monotonic() + 60
        while not pid_file.exists():
            assert proc.poll() is None, proc.stderr.read()
            assert time.monotonic() < deadline
            time.sleep(0.02)
        child = int(pid_file.read_text())
        proc.send_signal(number)
        out, err = proc.communicate(timeout=60)
        deadline = time.monotonic() + 10
        while _alive(child) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not _alive(child), "the list command still runs after collect stopped"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if child is not None and _alive(child):
            os.kill(child, signal.SIGKILL)
    assert proc.returncode == 128 + number
    assert out == b""
    assert err.decode().splitlines() == [f"jacked tests: collect got signal {number}, so it stores nothing."]
    assert store.collection_ids(repo.store) == set()


@POSIX
def test_an_interrupt_while_the_list_command_runs_stores_nothing(repo):
    # The terminal sends the interrupt to the list command too; collect waits for it, then stores nothing.
    interrupter = ("import os, signal, time\n"
                   "os.kill(os.getppid(), signal.SIGINT)\n"
                   "time.sleep(0.5)\n"
                   f"print({SHAPE!r})\n")
    proc = subprocess.run([sys.executable, "-c", _COLLECT, sys.executable, "-c", interrupter], cwd=repo.top,
                          capture_output=True, timeout=120)
    assert proc.returncode == 130
    assert proc.stdout == b""
    assert proc.stderr.decode().splitlines() == [
        "jacked tests: collect got an interrupt: it waits for the list command to stop, and then stores nothing."]
    assert store.collection_ids(repo.store) == set()


@POSIX
def test_a_stop_signal_after_the_list_command_stores_nothing(repo, here, monkeypatch):
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("a signal handler needs the main thread")
    leaked = []

    def caught(number, frame):
        leaked.append(number)

    previous = signal.signal(signal.SIGTERM, caught)
    real = listing.ids_from_listing

    def signal_then_read(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)  # collect's handler holds it: the list command is done
        return real(*args, **kwargs)

    monkeypatch.setattr(listing, "ids_from_listing", signal_then_read)
    try:
        result = invoke("collect", "--runner", "pytest", "--", *lister())
        restored = signal.getsignal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert leaked == [] and restored is caught  # collect put the handler of the test back
    assert result.exit_code == 128 + signal.SIGTERM
    assert result.stderr.splitlines() == [f"jacked tests: collect got signal {signal.SIGTERM}, so it stores nothing."]
    assert result.stdout == "" and store.collection_ids(repo.store) == set()


def test_an_interrupt_before_the_list_command_stores_nothing_and_gives_130(repo, here, monkeypatch):
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(tree, "tree_state", interrupt)
    result = invoke("collect", "--runner", "pytest", "--", *lister())
    assert result.exit_code == 130
    assert result.stderr.splitlines() == ["jacked tests: collect got an interrupt, so it stores nothing."]
    assert result.stdout == "" and store.collection_ids(repo.store) == set()


# --------------------------------------------------------------------------- ruling 42: nextest JSON listing


def test_a_batch_that_deletes_an_ignored_nextest_test_with_no_row_is_a_problem(world):
    # Ruling 42: the JSON collection shows the #[ignore] test, so its removal needs a row.
    listed = listing.ids_from_listing("nextest", (REPORTS / "nextest_json.list.txt").read_text(), root=world.top)
    ignored = "sample tests::skipped"
    sides = Sides(side(world, listed, runner="nextest"), side(world, [i for i in listed if i != ignored],
                                                             runner="nextest"))
    problems = reconcile(sides, make_ledger(world, []), 2, world.place)
    assert f"the test {ignored} is gone after batch 2, and no applied delete, consolidate or rename row of batch 2 " \
           "names it" in texts(problems)  # ruling 52: a row explains only its own batch

JSON_LISTER = ("import pathlib, sys\n"
               "sys.stdout.write(pathlib.Path(sys.argv[1]).read_text())\n")


def test_collect_of_nextest_reads_the_json_listing_and_keeps_the_ignored_test(repo, here):
    listing_file = REPORTS / "nextest_json.list.txt"
    result = invoke("collect", "--runner", "nextest", "--", sys.executable, "-c", JSON_LISTER, str(listing_file))
    assert result.exit_code == 0, result.stderr
    found = store.read_collection(repo.store, result.stdout.splitlines()[-1])
    assert "sample tests::skipped" in found.ids and len(found.ids) == 7


def test_collect_of_nextest_refuses_the_text_listing_by_its_form(repo, here):
    result = invoke("collect", "--runner", "nextest", "--", sys.executable, "-c", JSON_LISTER,
                    str(REPORTS / "nextest.list.txt"))
    assert result.exit_code == 1 and result.stdout == ""
    assert result.stderr.splitlines() == [
        "jacked tests: the nextest listing is not the JSON listing, which shows each #[ignore] test: give cargo "
        "nextest list --message-format json, so collect stores nothing."]
    assert store.collection_ids(repo.store) == set()


@pytest.mark.parametrize("name", ["--before", "--after"])
def test_ids_refuses_a_nextest_run_ref_from_batch_1(repo, here, name):
    first, second = _batch_with_run_refs(repo)
    before = _run_ref(repo, "20261127T100000", first, **({"runner": "nextest"} if name == "--before" else {}))
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE}, **({"runner": "nextest"} if name == "--after"
                                                                       else {}))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    ref = before if name == "--before" else after
    assert has_line(result, f"{name} {ref}: it is a run of nextest, whose JUnit report omits each #[ignore] test: use "
                            "the collections of the JSON listing as the refs (jacked tests collect --runner nextest -- "
                            "cargo nextest list --message-format json), from batch 1 on")


def test_collect_refuses_a_tree_that_is_not_clean(repo, here):
    (repo.top / "notes.txt").write_bytes(b"not committed\n")
    result = invoke("collect", "--runner", "pytest", "--", *lister())
    assert result.exit_code == 1
    assert len(result.stderr.splitlines()) == 1
    assert "commit the ledger and the edits first" in result.stderr
    assert store.collection_ids(repo.store) == set()


def test_a_list_command_that_fails_stores_nothing_and_exits_1(repo, here):
    result = invoke("collect", "--runner", "pytest", "--", *lister("3"))
    assert result.exit_code == 1 and "the pytest list command exited with 3" in result.stderr
    result = invoke("collect", "--runner", "pytest", "--", "jacked-no-such-list-program")
    assert result.exit_code == 1 and "cannot start" in result.stderr
    assert store.collection_ids(repo.store) == set()
    assert result.stdout == ""


def test_a_real_collection_error_stores_nothing_and_prints_the_line_number_not_the_text(repo, here, capsys):
    # The real capture: pytest printed this listing and exited 2 (PROVENANCE.json, pytest_import_error).
    path = REPORTS / "pytest_import_error.list.txt"
    [listed] = [c for run in provenance()["runs"] if run["name"] == "pytest_import_error"
                for c in run["commands"] if c["kind"] == "list"]
    assert listed["exit_code"] == 2
    argv = [sys.executable, "-c", "import sys; sys.stdout.write(open(sys.argv[1], encoding='utf-8').read()); "
                                  "sys.exit(2)", str(path)]
    result = invoke("collect", "--runner", "pytest", "--", *argv)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["jacked tests: the pytest listing holds an error at line 3 (the list "
                                          "command exited with 2), so collect stores nothing. Run the list "
                                          "command alone to see the error."]
    for fragment in ("ImportError", "sample_module_that_does_not_exist", "ERRORS", "test_broken"):
        assert fragment not in result.output and fragment not in capsys.readouterr().err
    assert store.collection_ids(repo.store) == set()


@pytest.mark.parametrize("runner", ["jest", "go"])
def test_collect_refuses_jest_and_go(repo, here, tmp_path, runner):
    marker = tmp_path / "ran"
    argv = [sys.executable, "-c", "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('x')", str(marker)]
    result = invoke("collect", "--runner", runner, "--", *argv)
    assert result.exit_code == 1
    assert len(result.stderr.splitlines()) == 1 and "run of the full gate" in result.stderr
    assert not marker.exists() and store.collection_ids(repo.store) == set()


def test_a_tree_that_git_cannot_read_after_the_listing_names_git_and_not_a_change(repo, here, monkeypatch):
    real = tree.tree_state
    calls = []

    def second_fails(cwd, **kw):
        calls.append(cwd)
        return real(cwd, **kw) if len(calls) == 1 else (None, "git cannot read the work tree (exit 128)")

    monkeypatch.setattr(tree, "tree_state", second_fails)
    result = invoke("collect", "--runner", "pytest", "--", *lister())
    assert result.exit_code == 1 and len(calls) == 2
    assert result.stderr.splitlines() == ["jacked tests: git cannot read the work tree (exit 128), so jacked tests "
                                          "cannot prove this tree. Run git status to see the cause."]
    assert store.collection_ids(repo.store) == set()


def test_collect_refuses_a_listing_with_no_id_and_a_list_command_that_changes_the_tree(repo, here):
    empty = [sys.executable, "-c", "print('no tests ran')"]
    result = invoke("collect", "--runner", "pytest", "--", *empty)
    assert result.exit_code == 1 and "holds no test ID" in result.stderr
    writer = [sys.executable, "-c", "import pathlib; pathlib.Path('cache.txt').write_text('x'); "
                                    "print('tests/test_calc.py::test_adds')"]
    result = invoke("collect", "--runner", "pytest", "--", *writer)
    assert result.exit_code == 1 and "the list command changed the tree" in result.stderr
    assert store.collection_ids(repo.store) == set()


def test_collect_keeps_an_id_that_the_listing_gives_two_times(repo, here):
    twice = [sys.executable, "-c", "print('tests/test_calc.py::test_adds'); print('tests/test_calc.py::test_adds')"]
    result = invoke("collect", "--runner", "pytest", "--", *twice)
    assert result.exit_code == 0, result.stderr
    found = store.read_collection(repo.store, result.stdout.splitlines()[-1])
    assert found.ids == ("tests/test_calc.py::test_adds", "tests/test_calc.py::test_adds")
    assert "collected 2 test IDs" in result.stderr


# --------------------------------------------------------------------------- reconcile: the test IDs


DUPLICATE = "src/duplicate.test.js > group > reads a number"


def _duplicate_sides(world: World, tmp_path) -> tuple[Sides, str]:
    """Run refs from the captured vitest_duplicate report: before has two tests with one title, after has one.

    Both sides go through the recorder's own reader and the store. The after
    report is the captured report without its second element of that title.
    """
    report = fixture_reports("vitest_duplicate")[0]
    text = report.read_text(encoding="utf-8")
    start_tag = '<testcase classname="src/duplicate.test.js" name="group &gt; reads a number"'
    second = text.index(start_tag, text.index(start_tag) + 1)
    end = text.index("</testcase>", second) + len("</testcase>")
    after_report = tmp_path / "after.xml"
    after_report.write_text(text[:second] + text[end:], encoding="utf-8")
    root = fixture_project("vitest_duplicate")
    found = []
    for when, path in (("20261127T100000", report), ("20261127T110000", after_report)):
        data = read_junit([path], root=root, report_root=REPORT_ROOT)
        found.append(store_run(world.store, when, exit_code=0, tests=list(data.tests), tree=world.base_tree,
                               commit=world.base_commit, command_sha=GATE, runner="vitest"))
    return Sides(id_set(world.store, found[0]), id_set(world.store, found[1])), found[0]


def test_a_vitest_batch_that_removes_one_of_two_tests_with_one_title_needs_a_row(world, tmp_path):
    # Spec F4, ruling 38: the two sides hold the same IDs, but one test of the two is gone.
    sides, baseline_run = _duplicate_sides(world, tmp_path)
    problems = reconcile(sides, make_ledger(world, [], baseline_run=baseline_run), 1, world.place)
    assert texts(problems) == [f"1 of the 2 tests with the ID {DUPLICATE} is gone after batch 1, and no applied "
                               "delete, consolidate or rename row of batch 1 names it"]
    row = applied("R001", DUPLICATE, kind="duplicate", keeper="src/duplicate.test.js > passes")
    assert reconcile(sides, make_ledger(world, [row], baseline_run=baseline_run), 1, world.place) == []


def test_a_later_batch_can_restore_a_test_that_an_earlier_batch_deleted(world):
    # The delete rule reads the rows of batch N: the delete row of batch 1 is history at batch 2.
    r1 = applied("R001", SHAPE, kind="shape", batch=1, keeper=None)
    r2 = make_row("R002", SHAPE, "retain", None, status="applied", batch=2, restore_reason="it guards a real bug")
    assert check(world, BASE_IDS - {SHAPE}, BASE_IDS, [r1, r2], batch=2) == []


def test_a_second_test_with_an_id_that_was_there_is_new_and_needs_a_row(world):
    added = check(world, BASE_IDS, [*BASE_IDS, SHAPE], [])
    assert texts(added) == [f"1 more test has the ID {SHAPE} after batch 1, and no applied row of batch 1 names it "
                            "in renamed_to or restores it"]


def test_a_removal_with_no_row_is_a_problem(world):
    problems = check(world, BASE_IDS, BASE_IDS - {SUBJECT}, [])
    assert texts(problems) == [f"the test {SUBJECT} is gone after batch 1, and no applied delete, consolidate or "
                               "rename row of batch 1 names it"]


def test_an_applied_delete_row_whose_test_is_still_collected_is_a_problem(world):
    problems = check(world, BASE_IDS, BASE_IDS, [applied("R001", SUBJECT)])
    assert texts(problems, "R001") == [f"the row deletes the test {SUBJECT}, and the test is still in the tests "
                                       "after batch 1"]


def test_a_planned_row_of_a_later_batch_is_not_a_problem(world):
    rows = [applied("R001", SUBJECT), make_row("R002", SUBJECT.replace("adds", "subtracts"), batch=2,
                                               keeper=KEEPER)]
    assert check(world, BASE_IDS, BASE_IDS - {SUBJECT}, rows) == []


def test_a_proposed_row_whose_test_was_removed_is_a_problem(world):
    row = make_row("R001", SUBJECT, keeper=KEEPER, status="proposed", protected="security")
    assert check(world, BASE_IDS, BASE_IDS, [row]) == []
    problems = check(world, BASE_IDS, BASE_IDS - {SUBJECT}, [row])
    assert texts(problems, "R001") == [f"the row is proposed, so its test {SUBJECT} must stay, and it is not in the "
                                       "tests after batch 1"]
    assert has(problems, None, f"the test {SUBJECT} is gone after batch 1")


def test_a_consolidation_that_renames_tests_passes_with_the_map(world):
    row = applied("R001", SUBTRACTS, mark="consolidate", kind="shape", renamed_to=[NEW])
    assert check(world, BASE_IDS, BASE_IDS - {SUBTRACTS} | {NEW}, [row]) == []


def test_a_split_of_one_test_into_two_passes_with_a_list_of_new_ids(world):
    new = [f"{NEW}[ints]", f"{NEW}[floats]"]
    row = applied("R001", SUBTRACTS, mark="consolidate", kind="shape", renamed_to=new)
    assert check(world, BASE_IDS, BASE_IDS - {SUBTRACTS} | set(new), [row]) == []
    assert has(check(world, BASE_IDS, BASE_IDS - {SUBTRACTS} | {new[0]}, [row]), "R001", new[1])


def _onto_line(old: str, new: str) -> str:
    return (f"the row renames 1 test of {old} away, so its new ID {new} must gain 1 in batch 1, and it gained 0: a "
            "rename keeps the count of its tests, and only a consolidate row can merge tests")


@pytest.mark.parametrize("protected", [None, "security"])
def test_a_rename_onto_a_test_that_already_exists_is_a_problem(world, protected):
    # Spec F2: a retain "rename" onto a test that is there removes the subject past every gate of a cut. R5-2: the
    # count rule refuses it (the new ID gains nothing); a rename onto an ID that gains its test is allowed.
    # Ruling 54: the protected form is also a rename onto another body (test_adds_again), so it needs the approval.
    row = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[KEEPER], protected=protected)
    gate = (f"the row renames the protected test {SUBJECT} to {KEEPER}, and the body of the new test is not the body "
            "of the old test apart from its name: a rename of a protected test that changes more than its name needs "
            "the approval of a cut, so give the row the status proposed and keep the test as it is")
    expected = [_onto_line(SUBJECT, KEEPER)] + ([gate] if protected else [])
    assert texts(check(world, BASE_IDS, BASE_IDS - {SUBJECT}, [row]), "R001") == expected


@pytest.mark.parametrize("mark", ["fix", "speed", "consolidate"])
def test_a_rename_of_any_mark_onto_a_test_that_already_exists_is_a_problem(world, mark):
    row = applied("R001", SUBTRACTS, mark=mark, kind="shape" if mark == "consolidate" else None,
                  renamed_to=[SHAPE])
    problems = check(world, BASE_IDS, BASE_IDS - {SUBTRACTS}, [row])
    if mark == "consolidate":  # a merge gives one test, and none came in
        assert texts(problems) == [f"the rows of batch 1 give the ID {SHAPE} 1 test, and 0 came in"]
    else:
        assert texts(problems) == [_onto_line(SUBTRACTS, SHAPE)]


def test_a_chain_of_renames_in_one_batch_passes(world):
    # SUBTRACTS takes the ID of SHAPE, and SHAPE gets a new ID: SHAPE is renamed away in the same batch.
    first = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[SHAPE])
    second = applied("R002", SHAPE, mark="retain", kind=None, renamed_to=[NEW])
    assert check(world, BASE_IDS, BASE_IDS - {SUBTRACTS} | {NEW}, [first, second]) == []


def test_a_row_that_renames_a_test_to_its_own_id_cannot_open_a_rename_onto_it(world):
    # Security review of 2f9b5611: KEEPER -> [KEEPER] put KEEPER in the renamed-away set, so the rename
    # SUBJECT -> [KEEPER] passed, and SUBJECT left with no cut.
    onto = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[KEEPER])
    itself = applied("R002", KEEPER, mark="retain", kind=None, renamed_to=[KEEPER])
    problems = check(world, BASE_IDS, BASE_IDS - {SUBJECT}, [onto, itself])
    assert texts(problems, "R002") == [
        f"the row names its own test {KEEPER} in renamed_to: a rename gives a test a new ID"]
    assert texts(problems, "R001") == [_onto_line(SUBJECT, KEEPER)]


def test_a_removal_after_a_restore_needs_a_new_row(world):
    # Ruling 52: a row explains only its own batch, so neither the delete row of batch 1 nor the restore of batch 2
    # explains a removal in batch 3.
    r1 = applied("R001", SHAPE, kind="shape", batch=1, keeper=None)
    r2 = make_row("R002", SHAPE, "retain", None, status="applied", batch=2, restore_reason="it guards a real bug")
    assert texts(check(world, BASE_IDS, BASE_IDS - {SHAPE}, [r1, r2], batch=3)) == [
        f"the test {SHAPE} is gone after batch 3, and no applied delete, consolidate or rename row of batch 3 "
        "names it"]


def test_a_removal_after_a_rename_gave_the_id_to_another_test_needs_a_new_row(world):
    # The ID went away in batch 1 (R001) and came back in batch 2 as the new ID of SUBTRACTS (R002). Ruling 52: the
    # rows of batches 1 and 2 do not explain its removal in batch 3.
    first = applied("R001", SHAPE, mark="retain", kind=None, renamed_to=[NEW], batch=1)
    second = applied("R002", SUBTRACTS, mark="retain", kind=None, renamed_to=[SHAPE], batch=2)
    assert texts(check(world, BASE_IDS, BASE_IDS - {SHAPE}, [first, second], batch=3)) == [
        f"the test {SHAPE} is gone after batch 3, and no applied delete, consolidate or rename row of batch 3 "
        "names it"]


def test_ids_refuses_a_counted_row_that_breaks_a_static_rule(world):
    # R2-3: a protected cut must be proposed. ids now runs the static rules on the rows that it counts, so a
    # protected test cannot go out with an applied delete row and wait for ledger verify to notice.
    protected = applied("R001", SUBJECT, protected="security")
    empty = applied("R002", SUBTRACTS, kind="shape", keeper=None, detects="")
    later = make_row("R003", OLD, kind="shape", batch=2, detects="")  # planned, batch 2: left to ledger verify
    found = check(world, BASE_IDS, BASE_IDS - {SUBJECT, SUBTRACTS}, [protected, empty, later])
    assert texts(found, "R001") == ["a protected delete row must have the status proposed"]
    assert texts(found, "R002") == ["the evidence field detects is empty"]
    assert texts(found, "R003") == []


def test_two_consolidate_rows_can_merge_two_tests_into_one_new_test(world):
    # R2-2: ids and ledger verify agree on one ledger (ledger_rows._renames: two consolidate rows can merge).
    rows = [applied(f"R00{i}", test_id, mark="consolidate", kind="shape", renamed_to=[NEW])
            for i, test_id in ((1, SUBJECT), (2, SUBTRACTS))]
    assert check(world, BASE_IDS, (BASE_IDS - {SUBJECT, SUBTRACTS}) | {NEW}, rows) == []
    assert ledger_rows.static_problems(make_ledger(world, rows), world.top) == []


def test_a_retain_rename_and_a_consolidate_onto_one_new_id_are_refused(world):
    # Ruling 46: the retain row is a part of a merge, which only consolidate rows can make.
    rows = [applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[NEW]),
            applied("R002", SUBTRACTS, mark="consolidate", kind="shape", renamed_to=[NEW])]
    problems = check(world, BASE_IDS, (BASE_IDS - {SUBJECT, SUBTRACTS}) | {NEW}, rows)
    assert texts(problems, None) == [] and texts(problems, "R001") == [static_merge_line(NEW)]
    assert texts(problems, "R002") == []


def static_merge_line(new: str, count: int = 2) -> str:
    return (f"the row is a part of a merge: {count} rows name the new ID {new} in renamed_to, and a merge is a cut, "
            "so only consolidate rows can merge tests")


def test_two_speed_rows_cannot_merge_two_protected_tests(world):
    # R3-3, the reviewer's probe at 101132cf: two applied speed rows of protected tests name one NEW, and the after
    # side holds one NEW. reconcile and the static rules gave no problem, so a protected test left with no proposal.
    rows = [applied(f"R00{i}", test_id, mark="speed", kind=None, renamed_to=[NEW], protected="security")
            for i, test_id in ((1, SUBJECT), (2, SUBTRACTS))]
    problems = check(world, BASE_IDS, (BASE_IDS - {SUBJECT, SUBTRACTS}) | {NEW}, rows)
    assert static_merge_line(NEW) in texts(problems, "R001") and static_merge_line(NEW) in texts(problems, "R002")


def heir_line(test_id: str, key: str, batch: int, old: str) -> str:
    """The line of a row of an ID that an earlier protected row renamed to (F4 of the review)."""
    return (f"the test {test_id} is protected: the protected row {key} of batch {batch} renamed {old} to it, so this "
            "row needs protected, as each row of a protected test does")


#: F4 of the review: batch 1 renames the protected SUBTRACTS to NEW with the same body; NEW is protected from then on.
HEIR, SECOND_HEIR = "tests/test_calc.py::test_other_name", "tests/test_calc.py::test_third_name"


@pytest.mark.parametrize("later", ["delete", "consolidate", "retain-rename", "speed-split"])
def test_a_test_that_a_protected_row_renamed_stays_protected_in_a_later_batch(world, later):
    rename = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW], protected="security")
    row = {"delete": applied("R002", NEW, batch=2),
           "consolidate": applied("R002", NEW, mark="consolidate", batch=2),
           "retain-rename": applied("R002", NEW, mark="retain", kind=None, renamed_to=[HEIR], batch=2),
           "speed-split": applied("R002", NEW, mark="speed", kind=None, renamed_to=[HEIR, SECOND_HEIR], batch=2)}[later]
    after = (BASE_IDS - {SUBTRACTS}) | ({HEIR} if "rename" in later or "split" in later else set())
    after |= {SECOND_HEIR} if later == "speed-split" else set()
    problems = check(world, (BASE_IDS - {SUBTRACTS}) | {NEW}, after, [rename, row], batch=2)
    assert heir_line(NEW, "R001", 1, SUBTRACTS) in texts(problems, "R002"), texts(problems)


def test_a_protected_heir_row_gets_the_gates_of_a_protected_row(world):
    # With protected on the later row, the cut gate applies (a protected delete must be proposed) and the heir line
    # goes. A row of the heir that cuts and renames nothing, and a row of batch 1 itself, need no protected.
    rename = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW], protected="security")
    cut = applied("R002", NEW, batch=2, protected="security")
    problems = check(world, (BASE_IDS - {SUBTRACTS}) | {NEW}, BASE_IDS - {SUBTRACTS}, [rename, cut], batch=2)
    assert "a protected delete row must have the status proposed" in texts(problems, "R002"), texts(problems)
    assert not any("needs protected" in text for text in texts(problems)), texts(problems)
    kept = applied("R002", NEW, mark="tier", kind=None, batch=2, tier_runner="nightly", tier_cadence="each night")
    problems = check(world, (BASE_IDS - {SUBTRACTS}) | {NEW}, (BASE_IDS - {SUBTRACTS}) | {NEW}, [rename, kept], batch=2)
    assert not any("needs protected" in text for text in texts(problems)), texts(problems)


@pytest.mark.parametrize("mark", ["retain", "consolidate"])
def test_one_row_whose_new_id_has_two_tests_after_the_batch(world, mark):
    # R3-11, and ruling 46 as amended in round 4: a rename of one test gives its new ID one test (it keeps the
    # count), and a consolidate row gives one, so the second test of that ID has no row. The count is the rule:
    # the old line "2 tests have its new ID" is gone (a rename of two duplicates to two tests is no merge).
    kind = "shape" if mark == "consolidate" else None
    row = applied("R001", SUBJECT, mark=mark, kind=kind, renamed_to=[NEW])
    problems = check(world, BASE_IDS, [*(BASE_IDS - {SUBJECT}), NEW, NEW], [row])
    assert texts(problems) == [f"2 tests with the ID {NEW} are new after batch 1, and the rows of batch 1 give that "
                               "ID 1: 1 more test has no row"]


def test_a_self_rename_does_not_explain_a_removal(world):
    itself = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[SUBJECT])
    problems = check(world, BASE_IDS, BASE_IDS - {SUBJECT}, [itself])
    assert any(text.startswith(f"the test {SUBJECT} is gone after batch 1") for text in texts(problems, None))


def test_two_renames_onto_one_new_id_are_refused_as_ledger_verify_refuses_them(world):
    # The security review of 2f9b5611: two retain rows onto one new ID with one test after. ids runs the
    # static rule of ledger verify (R2-3), so ids and verify give one answer, with one or two tests after.
    first = applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[NEW])
    second = applied("R002", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW])
    after = BASE_IDS - {SUBJECT, SUBTRACTS} | {NEW}
    line = static_merge_line(NEW)
    for after_side in (after, [*after, NEW]):
        problems = check(world, BASE_IDS, after_side, [first, second])
        assert line in texts(problems, "R001") and line in texts(problems, "R002")
    static = ledger_rows.static_problems(make_ledger(world, [first, second]), world.top)
    assert line in texts(static, "R001") and line in texts(static, "R002")


def test_a_consolidate_row_whose_test_is_still_there_is_a_problem(world):
    # Spec M3: the ledger claims a consolidation that did not happen.
    row = applied("R001", SUBTRACTS, mark="consolidate", kind="covered")
    assert texts(check(world, BASE_IDS, BASE_IDS, [row]), "R001") == [
        f"the row consolidates the test {SUBTRACTS}, and the test is still in the tests after batch 1"]


@pytest.mark.parametrize("mark,verb", [("delete", "cuts"), ("consolidate", "cuts"), ("retain", "renames")])
def test_a_row_of_the_batch_for_a_test_that_was_not_there_before_is_a_problem(world, mark, verb):
    # Spec M1 (its row half): the test of a cut or of a rename of batch N must be a test before batch N.
    ghost = "tests/test_calc.py::test_never_there"
    over = {"renamed_to": [NEW]} if mark == "retain" else {}
    row = applied("R001", ghost, mark=mark, kind=None if mark == "retain" else "covered", **over)
    after = BASE_IDS | {NEW} if mark == "retain" else BASE_IDS
    assert has(check(world, BASE_IDS, after, [row]), "R001",
               f"the row {verb} the test {ghost}, and it is not a test before batch 1")


def test_an_added_id_that_no_row_names_is_a_problem(world):
    problems = check(world, BASE_IDS, BASE_IDS | {NEW}, [])
    assert texts(problems) == [f"the test {NEW} is new after batch 1, and no applied row of batch 1 names it in "
                               "renamed_to or restores it"]


def test_a_renamed_to_that_is_not_collected_after_is_a_problem(world):
    row = applied("R001", SUBTRACTS, mark="consolidate", kind="shape", renamed_to=[NEW])
    problems = check(world, BASE_IDS, BASE_IDS - {SUBTRACTS}, [row])
    assert texts(problems, "R001") == [f"the new ID {NEW} of renamed_to is not in the tests after batch 1"]


def test_a_keeper_that_does_not_exist_after_the_batch_is_a_problem(world):
    problems = check(world, BASE_IDS, BASE_IDS - {SUBJECT, KEEPER}, [applied("R001", SUBJECT)])
    assert texts(problems, "R001") == [f"the keeper {KEEPER} is not in the tests after batch 1"]


def test_a_keeper_that_did_not_pass_in_the_after_run_is_a_problem(world):
    after_ids = BASE_IDS - {SUBJECT}
    for state in ("failed", "skipped", "flaky"):
        states = {test_id: "passed" for test_id in after_ids} | {KEEPER: state}
        sides = Sides(side(world, BASE_IDS), side(world, after_ids, states=states))
        problems = reconcile(sides, make_ledger(world, [applied("R001", SUBJECT)]), 1, world.place)
        assert texts(problems, "R001") == [f"the keeper {KEEPER} is {state} in the after run; a keeper must pass"]
    states = {test_id: "passed" for test_id in after_ids}
    sides = Sides(side(world, BASE_IDS), side(world, after_ids, states=states))
    assert reconcile(sides, make_ledger(world, [applied("R001", SUBJECT)]), 1, world.place) == []


def test_a_later_batch_can_cut_a_test_that_an_earlier_batch_renamed(world):
    stable = "tests/test_calc.py::test_adds_ints"
    rows = [applied("R001", SUBJECT, mark="retain", kind=None, renamed_to=[stable]),
            applied("R002", stable, batch=2)]
    first = BASE_IDS - {SUBJECT} | {stable}
    assert check(world, BASE_IDS, first, rows[:1]) == []
    assert check(world, first, first - {stable}, rows, batch=2) == []


def test_a_restore_batch_passes_only_with_the_reason_of_the_restore(world):
    restored = applied("R001", SUBJECT, mark="retain", kind="covered", batch=2,
                       restore_reason="the coverage diff showed that add lost its only test")
    before = BASE_IDS - {SUBJECT}
    assert check(world, before, BASE_IDS, [restored], batch=2) == []
    no_reason = dict(restored, restore_reason=None)
    assert has(check(world, before, BASE_IDS, [no_reason], batch=2), None, f"the test {SUBJECT} is new after batch 2")
    assert has(check(world, before, before, [restored], batch=2), "R001",
               f"the row restores the test {SUBJECT}, and it is not in the tests after batch 2")


def test_a_row_that_the_static_check_refuses_is_named_and_not_counted(world):
    row = applied("R001", SUBJECT, proof="not an object")
    problems = check(world, BASE_IDS, BASE_IDS - {SUBJECT}, [row])
    assert has(problems, "R001", "the row cannot be read, so the ID check cannot count it")
    assert has(problems, None, f"the test {SUBJECT} is gone after batch 1")


# --------------------------------------------------------------------------- reconcile: the trees


def commit_without(world: World, *paths: str) -> TreeId:
    for path in paths:
        git(world.repo, "rm", "-q", "-r", path)
    commit, tree_hash = commit_all(world.repo, "the batch")
    return TreeId(commit=commit, tree=tree_hash, clean=True)


def tree_check(world: World, after: TreeId, after_ids, rows):
    sides = Sides(side(world, BASE_IDS), side(world, after_ids, tree_hash=after.tree))
    return reconcile(sides, make_ledger(world, rows), 1, world.place)


def dead(world: World, form: str):
    after = commit_without(world, "tests/test_old.py")
    row = applied("R002", OLD, kind="dead-target", dead_target=form)
    return tree_check(world, after, BASE_IDS - {OLD}, [row])


def test_a_dead_target_path_that_exists_in_base_tree_is_a_problem(repo):
    assert has(dead(repo, "src/calc.py"), "R002", "the dead target src/calc.py is in the base tree, so it is not dead")


def test_a_dead_target_name_that_a_file_of_base_tree_holds_is_a_problem(repo):
    # src/calc.py defines add; tests/test_calc.py and tests/test_keep.py call it.
    assert has(dead(repo, "src/calc.py::add"), "R002", "the name add is in 3 file(s) of the base tree, so it is not dead")


def test_a_dead_target_name_that_the_subject_file_does_not_hold_is_a_problem(repo):
    problems = dead(repo, "src/legacy.py::old_fnuc")
    assert texts(problems) == ["the name old_fnuc is not a whole word in tests/test_old.py, so the dead target is "
                               "not linked to the test"]


@pytest.mark.parametrize("form", ["src/legacy.py", "src/legacy.py::old_func"])
def test_a_dead_target_whose_code_was_gone_before_the_run_passes(repo, form):
    assert dead(repo, form) == []


def test_the_dead_target_check_reads_the_tree_and_not_the_work_tree(repo):
    after = commit_without(repo, "tests/test_old.py")
    # The work tree now holds the dead file again and a test file with no link word; the trees do not.
    (repo.top / "src" / "legacy.py").write_bytes(b"def old_func():\n    return 1\n")
    (repo.top / "tests" / "test_old.py").write_bytes(b"def test_old():\n    assert True\n")
    for form in ("src/legacy.py", "src/legacy.py::old_func"):
        row = applied("R002", OLD, kind="dead-target", dead_target=form)
        assert tree_check(repo, after, BASE_IDS - {OLD}, [row]) == [], form


def test_a_dead_target_row_that_passed_in_the_baseline_is_a_problem_for_ids_too(repo):
    after = commit_without(repo, "tests/test_calc.py")
    gone = {test_id for test_id, file, _ in BASE_TESTS if file == "tests/test_calc.py"}
    rows = [applied("R001", SUBJECT, kind="dead-target", dead_target="src/legacy.py"),
            applied("R002", SUBTRACTS), applied("R003", "tests/test_calc.py::test_flaky", kind="shape")]
    problems = tree_check(repo, after, BASE_IDS - gone, rows)
    assert has(problems, "R001", "passed in the baseline, so it is not a dead target")
    assert not texts(problems, "R002") and not texts(problems, "R003")


def test_a_batch_that_deletes_a_file_with_no_test_is_a_problem(repo):
    after = commit_without(repo, "src/calc.py")
    assert texts(tree_check(repo, after, BASE_IDS, [])) == [
        "batch 1 deletes src/calc.py, a file that holds no test: a run never deletes production code"]


def test_a_batch_that_deletes_a_whole_test_file_passes(repo):
    after = commit_without(repo, "tests/test_shape.py")
    assert tree_check(repo, after, BASE_IDS - {SHAPE}, [applied("R001", SHAPE, kind="shape")]) == []


def test_a_deleted_test_file_that_only_the_baseline_names_holds_a_test(repo):
    # A collection whose IDs give no file (the pytest fallback ID) still finds the file in the baseline.
    after = commit_without(repo, "tests/test_shape.py")
    before = side(repo, BASE_IDS)
    sides = Sides(IdSet(ids=before.ids, tree=before.tree, command_sha=LIST_SHA, states=None, files=frozenset()),
                  side(repo, BASE_IDS - {SHAPE}, tree_hash=after.tree))
    assert reconcile(sides, make_ledger(repo, [applied("R001", SHAPE, kind="shape")]), 1, repo.place) == []
    problems = reconcile(sides, make_ledger(repo, [applied("R001", SHAPE, kind="shape")], baseline_run=None), 1,
                         repo.place)
    assert has(problems, None, "the ledger names no baseline run")
    assert has(problems, None, "batch 1 deletes tests/test_shape.py, a file that holds no test")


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


def _crate_cases():
    """The passing cases of the captured nextest run: unit tests of the lib in src/lib.rs, and one integration test."""
    project = fixture_project("nextest")
    data = read_junit(fixture_reports("nextest"), root=project, report_root=REPORT_ROOT)
    cases = [case for case in data.tests if case.state == "passed"]
    files = {name: (project / name).read_bytes() for name in ("Cargo.toml", "src/lib.rs", "tests/integration.rs")}
    assert {case.id: case.file for case in cases}["sample tests::passes"] == "src/lib.rs"
    assert {case.id: case.file for case in cases}["sample::integration passes_in_an_integration_test"] == (
        "tests/integration.rs")
    return files, cases


def test_a_batch_that_deletes_a_rust_file_of_unit_tests_is_a_problem(repo):
    # Ruling 39 (quality F3), on the captured nextest report: src/lib.rs holds the lib and its unit tests.
    files, cases = _crate_cases()
    assert texts(_deletion(repo, files, cases, "src/lib.rs", "nextest")) == [f"batch 1 deletes src/lib.rs, {IN_SOURCE}"]


def test_a_batch_that_deletes_a_rust_integration_test_file_passes(repo):
    files, cases = _crate_cases()
    assert _deletion(repo, files, cases, "tests/integration.rs", "nextest") == []


def test_a_batch_that_deletes_a_module_whose_only_test_is_a_doctest_is_a_problem(repo):
    # Spec M2: a doctest of src/calc.py makes the module "a file that holds a test".
    doc = "src/calc.py::calc.add"
    first = TreeId(commit=repo.base_commit, tree=repo.base_tree, clean=True)
    after = commit_without(repo, "src/calc.py")
    sides = Sides(id_set(repo.store, _collection(repo, first, [*BASE_IDS, doc], "pytest")),
                  id_set(repo.store, _collection(repo, after, BASE_IDS, "pytest")))
    row = applied("R001", doc, kind="the-past", keeper=None)
    assert texts(reconcile(sides, make_ledger(repo, [row]), 1, repo.place)) == [pytest_in_source("src/calc.py")]


@pytest.mark.parametrize("gone,problem", [("src/pkg/__init__.py", True), ("src/calc.py", True),
                                          ("tests/test_ok.py", False), ("tests/test_mod.py", False)])
def test_a_batch_cannot_delete_a_production_file_that_holds_a_captured_pytest_test(repo, gone, problem):
    # R2-7 and R2-8, on the captured pytest_shapes run: a doctest in the docstring of a package __init__.py
    # (src/pkg/__init__.py::pkg) and a plain test function in a production module (src/calc.py::test_inline).
    project = fixture_project("pytest_shapes")
    names = ("src/pkg/__init__.py", "src/calc.py", "tests/test_ok.py", "tests/test_mod.py")
    files = {name: (project / name).read_bytes() for name in names}
    found = texts(_deletion(repo, files, _shapes_cases(), gone, "pytest"))
    assert found == ([pytest_in_source(gone)] if problem else [])


@pytest.mark.parametrize("config,body,gone,shown", [
    # pytest-django: the project names tests.py (pytest-django FAQ: python_files = tests.py test_*.py *_tests.py).
    ("pytest.ini", b"[pytest]\npython_files = tests.py test_*.py *_tests.py\n", "app/tests.py", None),
    ("pytest.ini", b"[pytest]\npython_files = check_*.py\n", "tests/check_a.py", None),
    ("pytest.ini", b"[pytest]\npython_files = check_*.py\n", "tests/test_a.py", "check_*.py of pytest.ini"),
    ("pytest.ini", b"[pytest]\npython_files = *.py\n", "tests/test_a.py", "no pattern of pytest.ini"),
    ("pytest.ini", b"[pytest]\npython_files = *.py test_*.py\n", "tests/test_a.py", None),
    ("pytest.ini", b"# no section: pytest still reads this file, with the default\n", "src/calc_check.py",
     "test_*.py *_test.py of pytest.ini"),
    ("pyproject.toml", b"[tool.pytest.ini_options]\npython_files = [\"check_*.py\"]\n", "tests/check_a.py", None),
    ("pyproject.toml", b"[tool.pytest]\npython_files = [\"check_*.py\"]\n", "tests/check_a.py", None),
    ("pyproject.toml", b"[project]\nname = \"x\"\n", "tests/check_a.py", "test_*.py *_test.py of the pytest default"),
    ("pyproject.toml", b"[tool.pytest\n", "tests/check_a.py",
     "test_*.py *_test.py of the pytest default, because pyproject.toml cannot be read"),
    ("pytest.toml", b"[pytest]\npython_files = [\"check_*.py\"]\n", "tests/check_a.py", None),
    ("tox.ini", b"[pytest]\npython_files = check_*.py\n", "tests/check_a.py", None),
    ("setup.cfg", b"[tool:pytest]\npython_files = tests/check_*.py\n", "tests/check_a.py", None),
    ("setup.cfg", b"[metadata]\nname = x\n", "tests/check_a.py", "test_*.py *_test.py of the pytest default"),
])
def test_the_pytest_test_files_come_from_the_python_files_of_the_project_config(repo, config, body, gone, shown):
    # Ruling 41: a .py file of pytest tests that no python_files pattern names is production code.
    files = {config: body, gone: b"def test_one():\n    pass\n", "tests/test_keep2.py": b"def test_k():\n    pass\n"}
    cases = [make_case(f"{gone}::test_one", gone, 0.1), make_case("tests/test_keep2.py::test_k", "tests/test_keep2.py", 0.1)]
    found = texts(_deletion(repo, files, cases, gone, "pytest"))
    assert found == ([] if shown is None else [pytest_in_source(gone, shown)])


@pytest.mark.parametrize("pattern,kept", [("?*.py", False), ("[!t]*.py", False), ("*.py", False),
                                           ("test_*.py", True), ("tests.py", True), ("*_test.py", True)])
def test_a_pattern_that_matches_a_production_name_names_no_test_file(pattern, kept):
    # The ruling 41 amendment: the check reads what a pattern matches, not its syntax (?*.py got past that).
    from jacked.testdiet import pytest_files

    assert pytest_files._patterns(pattern, "ini") == ((pattern,) if kept else ())


@pytest.mark.parametrize("pattern", ["?*.py", "[!t]*.py"])
def test_a_production_module_stays_in_source_under_a_broad_pattern(repo, pattern):
    files = {"pytest.ini": f"[pytest]\npython_files = {pattern}\n".encode(), "src/calc.py": b"def test_one():\n    pass\n",
             "tests/test_keep2.py": b"def test_k():\n    pass\n"}
    cases = [make_case("src/calc.py::test_one", "src/calc.py", 0.1),
             make_case("tests/test_keep2.py::test_k", "tests/test_keep2.py", 0.1)]
    assert texts(_deletion(repo, files, cases, "src/calc.py", "pytest")) == [
        pytest_in_source("src/calc.py", "no pattern of pytest.ini")]


def test_a_batch_commit_that_widens_python_files_deletes_nothing_more(repo):
    # The ruling 41 amendment: a file is a test file only when the config of base_tree names it too.
    for path, data in {"pytest.ini": b"[pytest]\npython_files = test_*.py\n",
                       "tests/check_a.py": b"def test_one():\n    pass\n"}.items():
        (repo.top / path).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / path).write_bytes(data)
    _, base = commit_all(repo.repo, "the base tree: python_files names test_*.py")
    (repo.top / "pytest.ini").write_bytes(b"[pytest]\npython_files = test_*.py check_*.py\n")
    commit, wide = commit_all(repo.repo, "batch 1 widens python_files")
    after = commit_without(repo, "tests/check_a.py")
    test_id = "tests/check_a.py::test_one"
    sides = Sides(IdSet(ids=Counter({test_id: 1}), tree=TreeId(commit=commit, tree=wide, clean=True), command_sha=GATE,
                        states=None, files=frozenset({"tests/check_a.py"}), runner="pytest"),
                  IdSet(ids=Counter(), tree=after, command_sha=GATE, states=None, files=frozenset(), runner="pytest"))
    ledger_value = make_ledger(repo, [], base_tree=base)
    found = deletions.deleted_problems(sides, Check(ledger=ledger_value, place=repo.place), 1, lambda: None)
    assert texts(found) == [pytest_in_source("tests/check_a.py", "test_*.py of pytest.ini, in base_tree")]
    ledger_value["base_tree"] = wide  # the same config in both trees: the file is a test file
    assert deletions.deleted_problems(sides, Check(ledger=ledger_value, place=repo.place), 1, lambda: None) == []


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


#: INI shapes for the differential test of pytest_ini against the real iniconfig: comments, continuations,
#: sections, separators, line ends and each error that iniconfig raises.
_INI_SHAPES = [
    "[pytest]\npython_files = a.py  # b.py\n", "[pytest]\npython_files = a.py ; b.py\n",
    "[pytest]\npython_files =\n    a.py\n    # b.py\n    c.py\n", "[DEFAULT]\nx = 1\n[pytest]\n", "[pytest]\nx = 1\nx = 2\n",
    "[pytest]\n[pytest]\n", "x = 1\n[pytest]\n", "  cont\n[pytest]\n", "[pytest]\n  cont\n", "[]\n",
    "[pytest] # c\nx: y=z\n", "[pytest # c]\n", "[pytest]\nnovalue\n", "[ pytest ]\nx=1\n", "\ufeff[pytest]\n",
    "[pytest]\r\npython_files = a.py\r\n", "[pytest]\nx =\n\n    a\n", "; comment\n# c\n[s]\n", "[pytest]\nx = a\n\tb\n",
    "[pytest]\nkey with spaces = v\n", "[pytest]\n=v\n", "[a]\nx = 1\n[b]\nx = 2\n",
    "[pytest]\nx = 1\n  # indented comment\n  y\n", "", "\n\n", "[pytest]\nx:y:z\n", "[pytest]\na=b=c\n", "[p;q]\n",
    "[pytest]x\n", "[pytest]\n x = 1\n", "[pytest]\nx = 1 \\\n  2\n", "[pytest]\nx\t=\t1\n",
    "[pytest]\n[other]\ny = 2\n  z\n",
]


@pytest.mark.parametrize("text", _INI_SHAPES)
def test_read_ini_reads_each_shape_as_the_pinned_iniconfig_reads_it(text):
    # Round 3, item 3: pytest reads INI files with iniconfig, and jacked does not depend on it, so pytest_ini
    # follows its rules. The dev venv has iniconfig (pytest needs it), so the two readers are compared here.
    iniconfig = pytest.importorskip("iniconfig")
    from jacked.testdiet import pytest_ini

    try:
        expected = {name: dict(values) for name, values in iniconfig.IniConfig("x.ini", data=text).sections.items()}
    except iniconfig.ParseError:
        expected = "error"
    try:
        found = pytest_ini.read_ini(text)
    except pytest_ini.IniError:
        found = "error"
    assert found == expected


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


def _real_collect(repo: World, name: str) -> subprocess.CompletedProcess:
    """Write and commit the files of the scenario ``name``, and give the captured real pytest listing of them.

    Return the commit, and the listing as a finished process (stdout, exit code).
    """
    (step,), ((path, code),) = CAPTURE_SCENARIOS[name], captured("pytest_configs", name)
    for file_name, data in step.files.items():
        (repo.top / file_name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / file_name).write_bytes(data)
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=path.read_text(encoding="utf-8"), stderr="")


@pytest.mark.parametrize("config", sorted(_REFUSED_CONFIGS))
def test_a_config_that_pytest_refuses_gives_the_default_and_says_that_it_cannot_be_read(repo, config):
    # So the fail-closed default never stands for a config that a real gate runs with.
    name = config.split("-", 1)[0]
    proc = _real_collect(repo, f"refused-{config}")
    _, tree_hash = commit_all(repo.repo, f"a project with {config}")
    assert proc.returncode not in (0, 5), proc.stdout + proc.stderr
    from jacked.testdiet import pytest_files

    rule = pytest_files.file_rule(repo.top, tree_hash, "proj")
    assert rule.shown() == f"test_*.py *_test.py of the pytest default, because proj/{name} cannot be read"


@pytest.mark.parametrize("config", sorted(_REAL_CONFIGS))
def test_the_patterns_match_the_files_that_a_real_pytest_collects(repo, config):
    # The lead's check of ruling 41: a real pytest run in the project decides which files it collects.
    proc = _real_collect(repo, f"real-{config}")
    _, tree_hash = commit_all(repo.repo, f"a project with {config}")
    collected = {line.split("::", 1)[0] for line in proc.stdout.splitlines() if "::" in line}
    assert collected, proc.stdout + proc.stderr
    from jacked.testdiet import pytest_files

    rule = pytest_files.file_rule(repo.top, tree_hash, "proj")
    assert {name for name in _REAL_NAMES if rule.is_test_file(f"proj/{name}")} == collected


@pytest.mark.parametrize("pattern", ["repo/*.py", "{top}/*.py", "repo/src/*.py"])
def test_a_pattern_that_names_production_code_through_the_checkout_folder_names_no_test_file(repo, pattern):
    # The security review of 65925fc2: a pattern with "/" now matches the absolute path, as pytest does, so
    # "repo/*.py" (the folder of the checkout) names each .py file at the top. The production-name probe ran with
    # the top "/", so it kept that pattern, and calc.py became a test file that a batch can delete. The probe now
    # runs under the real top of the work tree, so such a pattern names no test file (it fails closed).
    from jacked.testdiet import pytest_files

    value = pattern.format(top=repo.top.as_posix())
    (repo.top / "pytest.ini").write_text(f"[pytest]\npython_files = {value} test_*.py\n", encoding="utf-8")
    _, tree_hash = commit_all(repo.repo, "a pattern that names the checkout folder")
    rule = pytest_files.file_rule(repo.top, tree_hash, ".")
    assert rule.patterns == ("test_*.py",), rule.patterns
    assert not rule.is_test_file("src/calc.py") and rule.is_test_file("tests/test_calc.py")


def doctest_in_source(path: str, shown: str = "test*.txt of the pytest default") -> str:
    return (f"batch 1 deletes {path}, a file of pytest tests that no doctest glob names ({shown}): its tests are "
            "in-source unit tests, so it holds production code, and a batch edits it and never deletes it")


@pytest.mark.parametrize("config,gone,shown", [
    # R3-4: README.md::README.md (a --doctest-glob of the gate command, which a record cannot show) is in-source.
    (None, "README.md", "test*.txt of the pytest default"),
    ("[pytest]\naddopts = --doctest-glob='*.md'\n", "README.md", None),
    (None, "docs/test_guide.txt", None),
    # R4-6: a glob of addopts takes the place of the default test*.txt, as in pytest (_pytest/doctest.py:151).
    ("[pytest]\naddopts = --doctest-glob=*.rst\n", "README.md", "*.rst of pytest.ini"),
    # R5-7, the ruling 41 guard: a glob that names a production probe name (so each file) names no test file.
    ("[pytest]\naddopts = --doctest-glob=*\n", "README.md", "no pattern of pytest.ini"),
    ("[pytest]\naddopts = --doctest-glob=?* --doctest-glob=*.md\n", "README.md", None),
    ("[pytest]\naddopts = --doctest-glob=?*\n", "docs/notes.txt", "no pattern of pytest.ini"),
])
def test_a_doctest_text_file_is_a_test_file_only_when_a_doctest_glob_names_it(repo, config, gone, shown):
    files = {gone: b">>> 1 + 1\n2\n", "tests/test_keep2.py": b"def test_k():\n    pass\n"}
    if config is not None:
        files["pytest.ini"] = config.encode()
    cases = [make_case(f"{gone}::{gone.rsplit('/', 1)[-1]}", gone, 0.1),
             make_case("tests/test_keep2.py::test_k", "tests/test_keep2.py", 0.1)]
    found = texts(_deletion(repo, files, cases, gone, "pytest"))
    assert found == ([] if shown is None else [doctest_in_source(gone, shown)])


@pytest.mark.parametrize("config,shown", [(None, "test*.txt of the pytest default"),
                                          ("[pytest]\naddopts = --doctest-glob='*.md'\n", None)])
def test_a_collection_side_names_the_doctest_text_file_of_its_id(repo, config, shown):
    # R5-4: the collection ID README.md::README.md names the file README.md, so the deletion rule reads it as a
    # doctest text file, never as "a file that holds no test".
    files = {"README.md": b">>> 1 + 1\n2\n", "tests/test_keep2.py": b"def test_k():\n    pass\n"}
    if config is not None:
        files["pytest.ini"] = config.encode()
    for name, data in files.items():
        (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / name).write_bytes(data)
    commit, tree_hash = commit_all(repo.repo, "a doctest text file")
    after = commit_without(repo, "README.md")
    kept = ["tests/test_keep2.py::test_k"]
    sides = Sides(id_set(repo.store, _collection(repo, TreeId(commit=commit, tree=tree_hash, clean=True),
                                                 ["README.md::README.md", *kept], "pytest")),
                  id_set(repo.store, _collection(repo, after, kept, "pytest")))
    assert sides.before.files == {"README.md", "tests/test_keep2.py"}  # the side itself, with no baseline to help
    baseline = store_run(repo.store, "20261127T100000", exit_code=0, tree=tree_hash, commit=commit, command_sha=GATE,
                         runner="pytest", tests=[make_case("README.md::README.md", "README.md", 0.1),
                                                 make_case(kept[0], "tests/test_keep2.py", 0.1)])
    row = applied("R001", "README.md::README.md", kind="the-past", keeper=None)
    ledger = make_ledger(repo, [row], base_tree=tree_hash, baseline_run=baseline)
    assert texts(reconcile(sides, ledger, 1, repo.place)) == ([] if shown is None else [doctest_in_source("README.md",
                                                                                                         shown)])


def test_the_doctest_glob_of_addopts_names_the_file_that_a_real_pytest_collects(repo):
    # R3-4: a real pytest with --doctest-glob='*.md' in addopts gives README.md::README.md, and the rule names it.
    proc = _real_collect(repo, "doctest-glob-md")
    _, tree_hash = commit_all(repo.repo, "a project with a doctest in README.md")
    assert "README.md::README.md" in proc.stdout.splitlines(), proc.stdout + proc.stderr
    from jacked.testdiet import pytest_files

    rule = pytest_files.file_rule(repo.top, tree_hash, "proj")
    assert rule.names("proj/README.md") and not pytest_files.FileRule(pytest_files.DEFAULT_PATTERNS,
                                                                          "d").names("proj/README.md")


@pytest.mark.parametrize("gone,shown", [
    # Ruling 48 (a): a file is a test file only when every config from the gate folder down to its folder names it.
    ("proj/tests/test_b.py", "check_*.py test_check_*.py of proj/tests/pytest.ini"),
    ("proj/tests/check_a.py", "test_*.py *_test.py of the pytest default"),
    ("proj/tests/test_check_c.py", None),
    ("proj/other/test_d.py", None),
])
def test_each_config_on_the_path_from_the_gate_folder_must_name_the_file(repo, gone, shown):
    files = {"proj/tests/pytest.ini": b"[pytest]\npython_files = check_*.py test_check_*.py\n", gone:
             b"def test_one():\n    pass\n", "proj/keep/test_keep2.py": b"def test_k():\n    pass\n"}
    for path, data in files.items():
        (repo.top / path).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / path).write_bytes(data)
    commit, tree_hash = commit_all(repo.repo, "a config below the gate folder")
    after = commit_without(repo, gone)
    name = gone.removeprefix("proj/")
    sides = Sides(IdSet(ids=Counter({f"{name}::test_one": 1}), tree=TreeId(commit=commit, tree=tree_hash, clean=True),
                        command_sha=GATE, states=None, files=frozenset({name}), folder="proj", runner="pytest"),
                  IdSet(ids=Counter(), tree=after, command_sha=GATE, states=None, files=frozenset(), folder="proj",
                        runner="pytest"))
    ledger_value = make_ledger(repo, [], base_tree=tree_hash)
    found = deletions.deleted_problems(sides, Check(ledger=ledger_value, place=repo.place), 1, lambda: None)
    assert texts(found) == ([] if shown is None else [pytest_in_source(gone, shown)])


def test_collect_refuses_a_pytest_listing_whose_rootdir_is_a_subfolder_with_its_own_config(repo, here,
                                                                                           monkeypatch):
    # Ruling 48 (b), the round 3 probe: "pytest tests" with a tests/pytest.ini takes the rootdir tests/, so the IDs
    # name test_calc.py, not tests/test_calc.py. collect refuses the run and names that config; it never guesses.
    (repo.top / "tests" / "pytest.ini").write_bytes(_TESTS_CONFIG["tests/pytest.ini"])
    commit_all(repo.repo, "a config in tests/")
    result = invoke("collect", "--runner", "pytest", "--", *_replayed_listing(repo, "world-config-below"))
    assert result.exit_code == 1, result.stderr
    assert has_line(result, "the pytest IDs name their files from tests, not from the gate folder . (such as "
                            "test_calc.py): pytest took its rootdir from tests/pytest.ini, so run the gate from "
                            "tests; collect stores nothing"), result.stderr
    assert store.collection_ids(repo.place.store) == set()
    # The control: with no path argument, pytest keeps its rootdir at the gate folder, and collect stores the IDs.
    result = invoke("collect", "--runner", "pytest", "--", *_replayed_listing(repo, "world-config-below-control"))
    assert result.exit_code == 0, result.stderr


def test_the_config_of_the_gate_folder_wins_over_the_config_above_it(repo):
    from jacked.testdiet import pytest_files

    files = {"pytest.ini": b"[pytest]\npython_files = top_*.py\n", "app/pytest.ini": b"[pytest]\npython_files = app_*.py\n"}
    for path, data in files.items():
        (repo.top / path).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / path).write_bytes(data)
    _, tree_hash = commit_all(repo.repo, "two configs")
    assert pytest_files.file_rule(repo.top, tree_hash, "app").shown() == "app_*.py of app/pytest.ini"
    assert pytest_files.file_rule(repo.top, tree_hash, ".").shown() == "top_*.py of pytest.ini"
    assert pytest_files.file_rule(repo.top, tree_hash, "app/sub").shown() == "app_*.py of app/pytest.ini"


def test_a_missing_baseline_of_a_dead_target_batch_gives_one_line(world):
    # R2-9: the baseline is read one time, and its reason prints one time.
    row = applied("R002", OLD, kind="dead-target", dead_target="skip", keeper=None)
    problems = check(world, BASE_IDS, BASE_IDS - {OLD}, [row], baseline_run="20261101T000000000000Z-0a0b0c0d")
    lines = [text for text in texts(problems) if "the baseline run is not in the history of this clone" in text]
    assert lines == ["the baseline run is not in the history of this clone, so ids cannot read the baseline that "
                     "this batch needs"]


def test_the_deletion_rule_reads_the_before_tree_of_a_subfolder_gate_one_time(repo, monkeypatch):
    # R2-13: the known files and the in-source files come from one resolve of the before tree.
    (repo.top / "app" / "tests").mkdir(parents=True)
    (repo.top / "app" / "tests" / "test_x.py").write_bytes(b"def test_x():\n    pass\n")
    commit, tree_hash = commit_all(repo.repo, "a subfolder gate")
    first = TreeId(commit=commit, tree=tree_hash, clean=True)
    after = commit_without(repo, "app/tests/test_x.py")
    test_id = "tests/test_x.py::test_x"
    sides = Sides(IdSet(ids=Counter({test_id: 1}), tree=first, command_sha=GATE, states=None,
                        files=frozenset({"tests/test_x.py"}), folder="app", runner="pytest"),
                  IdSet(ids=Counter(), tree=after, command_sha=GATE, states=None, files=frozenset(), folder="app",
                        runner="pytest"))
    calls = []
    real = treefiles.tree_paths
    monkeypatch.setattr(treefiles, "tree_paths", lambda top, tree_id, env=None: calls.append(tree_id) or real(
        top, tree_id, env))
    found = deletions.deleted_problems(sides, Check(ledger=make_ledger(repo, []), place=repo.place), 1, lambda: None)
    assert found == [] and calls.count(tree_hash) == 1


def test_a_vitest_batch_in_a_subfolder_lists_the_before_tree_one_time(repo, monkeypatch):
    # R3-7: side_paths and the vitest in-source check read one listing of the before tree. The R2-13 test patched
    # only treefiles.tree_paths, so it could not see the second "git ls-tree -r" of _vitest_in_source.
    (repo.top / "app" / "src").mkdir(parents=True)
    (repo.top / "app" / "src" / "a.test.js").write_bytes(b"test('a', () => {});\n")
    commit, tree_hash = commit_all(repo.repo, "a vitest gate in app")
    after = commit_without(repo, "app/src/a.test.js")
    test_id = "src/a.test.js > a"
    sides = Sides(IdSet(ids=Counter({test_id: 1}), tree=TreeId(commit=commit, tree=tree_hash, clean=True),
                        command_sha=GATE, states=None, files=frozenset({"src/a.test.js"}), folder="app",
                        runner="vitest"),
                  IdSet(ids=Counter(), tree=after, command_sha=GATE, states=None, files=frozenset(), folder="app",
                        runner="vitest"))
    listed = []
    real = tree.git

    def spy(top, *args, **kwargs):
        if "ls-tree" in args and tree_hash in args:
            listed.append(args)
        return real(top, *args, **kwargs)

    monkeypatch.setattr(tree, "git", spy)
    found = deletions.deleted_problems(sides, Check(ledger=make_ledger(repo, []), place=repo.place), 1, lambda: None)
    assert found == [] and len(listed) == 1, listed


@pytest.mark.parametrize("name", ["src/a b.js", pytest.param("src/a\nb.js", marks=pytest.mark.skipif(
    os.name == "nt", reason="Windows refuses a file name with a newline")), "src/caf\u00e9.js"])
def test_the_vitest_in_source_check_reads_the_body_of_any_path(repo, monkeypatch, name):
    # R2-14: the bodies come from git cat-file --batch on standard input, so no deleted path goes on a command
    # line (Windows limits one to 32,767 characters, and a large batch of script files passed that).
    files = {name: VITEST_IN_SOURCE, "src/b.test.js": b"test('b', () => {});\n"}
    cases = [make_case(f"{name} > adds", name, 0.1), make_case("src/b.test.js > b", "src/b.test.js", 0.1)]
    argvs = []
    real = tree.git

    def recorded(cwd, *args, **kwargs):
        argvs.append(args)
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(tree, "git", recorded)
    assert texts(_deletion(repo, files, cases, name, "vitest")) == [f"batch 1 deletes {one_line(name)}, {IN_SOURCE}"]
    assert not any(name in arg for args in argvs for arg in args if isinstance(arg, str))


VITEST_IN_SOURCE = (b"export const sum = (a, b) => a + b;\n\nif (import.meta.vitest) {\n"
                    b"  const { test, expect } = import.meta.vitest;\n  test('adds', () => expect(sum(1, 2)).toBe(3));\n}\n")


@pytest.mark.parametrize("gone,problem", [("src/sum.js", True), ("src/b.test.js", False)])
def test_a_batch_that_deletes_a_vitest_in_source_file_is_a_problem(repo, gone, problem):
    files = {"src/sum.js": VITEST_IN_SOURCE, "src/b.test.js": b"test('b', () => {});\n"}
    cases = [make_case("src/sum.js > adds", "src/sum.js", 0.1), make_case("src/b.test.js > b", "src/b.test.js", 0.1)]
    found = texts(_deletion(repo, files, cases, gone, "vitest"))
    assert found == ([f"batch 1 deletes {gone}, {IN_SOURCE}"] if problem else [])


#: For each runner: the file as it names it for a gate in the folder app, and the file that it is in the tree.
#: The tree holds app/app/<f> and app/<f>, so a top-relative file that the resolver reads from the gate
#: folder first gives the wrong file.
_NAMED = {"pytest": ("app/test_x.py", "app/app/test_x.py"), "vitest": ("app/a.test.js", "app/app/a.test.js"),
          "jest": ("app/a.test.js", "app/app/a.test.js"), "playwright": ("app/a.spec.js", "app/app/a.spec.js"),
          "go": ("app/x_test.go", "app/x_test.go"), "nextest": ("app/src/lib.rs", "app/src/lib.rs")}


@pytest.mark.parametrize("runner", sorted(_NAMED))
def test_each_runner_resolves_its_files_from_its_own_root_in_an_f_f_tree(repo, runner):
    for _, path in sorted(set(_NAMED.values())):
        for name in (path, path.replace("app/app/", "app/") if path.startswith("app/app/") else "app/" + path):
            (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
            (repo.top / name).write_bytes(b"x\n")
    commit, tree_hash = commit_all(repo.repo, "an F/F/x and F/x tree")
    named, real = _NAMED[runner]
    at = TreeId(commit=commit, tree=tree_hash, clean=True)
    one = IdSet(ids=Counter({"t": 1}), tree=at, command_sha=GATE, states=None, files=frozenset({named}),
                folder="app", runner=runner)
    assert side_files(repo.top, one) == {real}
    run_id = store_run(repo.store, "20261127T100000", exit_code=0, tests=[make_case("t", named, 0.1)], tree=tree_hash,
                       commit=commit, command_sha=GATE, folder="app", runner=runner)
    value, _ = baseline.load_baseline(repo.store, make_ledger(repo, [], base_tree=tree_hash, baseline_run=run_id),
                                      store.read_runs(repo.store))
    assert baseline_files(repo.top, tree_hash, value) == {"t": real}


def test_resolve_files_finds_a_file_of_a_subfolder_gate_in_the_tree(repo):
    (repo.top / "sub" / "tests").mkdir(parents=True)
    (repo.top / "sub" / "tests" / "test_x.py").write_bytes(b"def test_a():\n    pass\n")
    _, tree_hash = commit_all(repo.repo, "a subfolder gate")
    assert resolve_files(repo.top, tree_hash, "sub", {"tests/test_x.py", "tests/test_calc.py", "tests/none.py"}) == {
        "tests/test_x.py": "sub/tests/test_x.py", "tests/test_calc.py": "tests/test_calc.py"}
    assert resolve_files(repo.top, tree_hash, ".", {"tests/none.py", None}) == {"tests/none.py": "tests/none.py"}


PKG = "tests/pkg/test_p.py::test_p"


def _with_pkg(world: World, extra: dict[str, bytes] | None = None) -> TreeId:
    """Commit a test folder tests/pkg with an __init__.py, a conftest.py and one test file."""
    files = {"tests/pkg/__init__.py": b"", "tests/pkg/conftest.py": b"import pytest\n",
             "tests/pkg/test_p.py": b"def test_p():\n    pass\n", **(extra or {})}
    for name, data in files.items():
        (world.top / name).parent.mkdir(parents=True, exist_ok=True)
        (world.top / name).write_bytes(data)
    commit, tree_hash = commit_all(world.repo, "a test folder")
    return TreeId(commit=commit, tree=tree_hash, clean=True)


def _pkg_check(world: World, before: TreeId, after: TreeId, before_ids, after_ids):
    """``reconcile`` of a batch that deletes ``before_ids - after_ids``, each with an applied delete row."""
    rows = [applied(f"R{index:03d}", test_id, kind="shape")
            for index, test_id in enumerate(sorted(set(before_ids) - set(after_ids)), start=1)]
    sides = Sides(side(world, before_ids, tree_hash=before.tree), side(world, after_ids, tree_hash=after.tree))
    return reconcile(sides, make_ledger(world, rows), 1, world.place)


def test_a_batch_that_empties_a_test_folder_can_delete_its_init_and_conftest(repo):
    before = _with_pkg(repo)
    after = commit_without(repo, "tests/pkg")
    assert _pkg_check(repo, before, after, BASE_IDS | {PKG}, BASE_IDS) == []


def test_the_init_and_conftest_of_a_folder_that_stays_or_holds_a_helper_are_problems(repo):
    line = "batch 1 deletes {}, a file that holds no test: a run never deletes production code"
    before = _with_pkg(repo, {"tests/pkg/test_q.py": b"def test_q():\n    pass\n"})
    after = commit_without(repo, "tests/pkg/__init__.py", "tests/pkg/conftest.py", "tests/pkg/test_p.py")
    stays = BASE_IDS | {"tests/pkg/test_q.py::test_q"}
    assert texts(_pkg_check(repo, before, after, stays | {PKG}, stays)) == [
        line.format("tests/pkg/__init__.py"), line.format("tests/pkg/conftest.py")]


def test_a_deleted_helper_of_an_emptied_folder_takes_its_init_and_conftest_with_it(repo):
    line = "batch 1 deletes {}, a file that holds no test: a run never deletes production code"
    before = _with_pkg(repo, {"tests/pkg/helpers.py": b"def make():\n    return 1\n"})
    after = commit_without(repo, "tests/pkg")
    assert texts(_pkg_check(repo, before, after, BASE_IDS | {PKG}, BASE_IDS)) == [
        line.format("tests/pkg/__init__.py"), line.format("tests/pkg/conftest.py"), line.format("tests/pkg/helpers.py")]


def test_an_init_of_a_removed_folder_with_no_test_is_a_problem(repo):
    before = _with_pkg(repo, {"tests/other/__init__.py": b""})
    after = commit_without(repo, "tests/other")
    assert texts(_pkg_check(repo, before, after, BASE_IDS | {PKG}, BASE_IDS | {PKG})) == [
        "batch 1 deletes tests/other/__init__.py, a file that holds no test: a run never deletes production code"]


def test_an_init_of_a_folder_whose_module_stays_is_a_problem(repo):
    # src/pkg keeps mod.py, so the folder stays and its __init__.py is production code.
    before = _with_pkg(repo, {"src/pkg/__init__.py": b"", "src/pkg/mod.py": b"VALUE = 1\n",
                              "src/pkg/test_x.py": b"def test_x():\n    pass\n"})
    after = commit_without(repo, "src/pkg/__init__.py", "src/pkg/test_x.py")
    gone = "src/pkg/test_x.py::test_x"
    assert texts(_pkg_check(repo, before, after, BASE_IDS | {PKG, gone}, BASE_IDS | {PKG})) == [
        "batch 1 deletes src/pkg/__init__.py, a file that holds no test: a run never deletes production code"]


def test_the_real_vitest_listing_omits_the_skipped_test_that_its_report_holds():
    # The premise of ruling 37, from the captured vitest run and listing.
    report = read_junit(fixture_reports("vitest"), root=fixture_project("vitest"), report_root=REPORT_ROOT)
    skipped = [case.id for case in report.tests if case.state == "skipped"]
    assert skipped == ["src/sample.test.js > skipped"]
    listed = listing.ids_from_listing("vitest", fixture_listing("vitest"), root=Path(REPORT_ROOT))
    assert listed and skipped[0] not in listed
    assert "vitest" in ids.LISTING_OMITS_SKIPPED


def test_collect_refuses_vitest_and_names_the_run_ids_of_the_gates(repo, here, tmp_path):
    marker = tmp_path / "ran"
    argv = [sys.executable, "-c", "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('x')", str(marker)]
    result = invoke("collect", "--runner", "vitest", "--", *argv)
    assert result.exit_code == 1 and result.stdout == ""
    assert result.stderr.splitlines() == [
        "jacked tests: collect cannot list the tests of vitest: its listing omits skipped tests, so a collection "
        "cannot show the removal of a skipped test. Use the run IDs of the two gates as the refs of ids "
        "(jacked tests run --kind full), from batch 1 on."]
    assert not marker.exists() and store.collection_ids(repo.store) == set()


def _collection(world: World, at: TreeId, test_ids, runner: str) -> str:
    """Write one collection of ``runner`` on the tree ``at`` straight into the store. Return its ID."""
    found = store.Collection(id=history.new_run_id(), created="2026-11-27T09:00:00+00:00", runner=runner,
                             folder=".", command_sha="9b" * 32, tree=at, ids=tuple(sorted(test_ids)))
    store.write_collection(world.store, found)
    return found.id


def test_vitest_run_refs_pass_batch_1_and_then_a_batch_2_with_a_row_of_a_skipped_test(repo, here):
    # Quality F1, its way forward: with run refs from batch 1, the id_command_sha pin (the gate) holds at
    # batch 2, and a dead-target skip row of a test that is skipped in the baseline passes.
    rows = [shape_row(), make_row("R002", OLD, kind="dead-target", dead_target="skip", batch=2)]
    write_ledger(repo, make_ledger(repo, rows))
    commit, tree_hash = commit_all(repo.repo, "the ledger")
    first = _run_ref(repo, "20261127T100000", TreeId(commit=commit, tree=tree_hash, clean=True), runner="vitest")

    def run_after(number: int, when: str, gone: set[str], edit) -> str:
        edit()
        value = read_ledger(repo)
        for row in value["rows"]:
            if row["batch"] == number:
                row["status"] = "applied"
        write_ledger(repo, value)
        commit, tree_hash = commit_all(repo.repo, f"batch {number}")
        return _run_ref(repo, when, TreeId(commit=commit, tree=tree_hash, clean=True), gone=gone, runner="vitest")

    second = run_after(1, "20261127T110000", {SHAPE}, drop_shape(repo))
    result = check_ids(first, second, ledger_file(repo))
    assert result.exit_code == 0, result.stderr
    assert read_ledger(repo)["id_command_sha"] == "9a" * 32
    commit_all(repo.repo, "the ledger of batch 1")
    third = run_after(2, "20261127T120000", {SHAPE, OLD}, lambda: git(repo.repo, "rm", "-q", "tests/test_old.py"))
    result = check_ids(second, third, ledger_file(repo), batch=2)
    assert result.exit_code == 0, result.stderr
    assert set(read_ledger(repo)["batches"]) == {"1", "2"}


def test_ids_refuses_a_collection_of_vitest_from_batch_1(repo, here):
    # Spec F3: the batch deletes a test that is skipped in the baseline and adds no row. vitest list omits
    # the skipped test on both sides, so two collections show no removal, and the batch passed.
    write_ledger(repo, make_ledger(repo, []))
    commit, tree_hash = commit_all(repo.repo, "the ledger")
    first = TreeId(commit=commit, tree=tree_hash, clean=True)
    (repo.top / "tests" / "test_shape.py").write_bytes(b"def test_shape_one():\n    assert True\n")
    commit, tree_hash = commit_all(repo.repo, "batch 1 deletes a skipped test")
    second = TreeId(commit=commit, tree=tree_hash, clean=True)
    listed = ["src/a.test.js > passes"]
    refs = [_collection(repo, first, listed, "vitest"), _collection(repo, second, listed, "vitest")]
    data = ledger_file(repo).read_bytes()
    result = check_ids(*refs, ledger_file(repo))
    assert result.exit_code == 1
    line = ("it is a collection of vitest, whose listing omits skipped tests: use the run IDs of the two gates as "
            "the refs (jacked tests run --kind full), from batch 1 on")
    assert result.stderr.splitlines() == [f"jacked tests: --before {refs[0]}: {line}",
                                          f"jacked tests: --after {refs[1]}: {line}"]
    assert ledger_file(repo).read_bytes() == data


def test_vitest_run_refs_show_a_skipped_test_that_a_batch_removes(repo, here):
    # With run refs, the removal of a skipped test is a removal: it needs a row.
    write_ledger(repo, make_ledger(repo, []))
    commit, tree_hash = commit_all(repo.repo, "the ledger")
    first = TreeId(commit=commit, tree=tree_hash, clean=True)
    drop_shape(repo)()
    commit, tree_hash = commit_all(repo.repo, "batch 1 deletes the skipped test and adds no row")
    second = TreeId(commit=commit, tree=tree_hash, clean=True)
    skipped = [make_case(test_id, file, 0.0, "skipped" if test_id == SHAPE else state)
               for test_id, file, state in BASE_TESTS]
    before = _run_ref(repo, "20261127T100000", first, runner="vitest", tests=skipped)
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE}, runner="vitest")
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, f"the test {SHAPE} is gone after batch 1")


def test_the_dead_target_link_check_finds_the_test_file_of_a_subfolder_gate(repo):
    files = {"sub/src/gone.py": b"def gone_func():\n    return 1\n",
             "sub/tests/test_gone.py": (b"import pytest\n\ngone = pytest.importorskip(\"gone\")\n\n\n"
                                        b"def test_g():\n    assert gone.gone_func() == 1\n"),
             "sub/tests/test_stay.py": b"def test_s():\n    pass\n"}
    for name, data in files.items():
        (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / name).write_bytes(data)
    commit_all(repo.repo, "a subfolder gate")
    base = commit_without(repo, "sub/src/gone.py")
    gone, stay = "tests/test_gone.py::test_g", "tests/test_stay.py::test_s"
    run_id = store_run(repo.store, "20261127T090000", exit_code=0, tree=base.tree, commit=base.commit,
                       command_sha=GATE, folder="sub",
                       tests=[make_case(gone, "tests/test_gone.py", 1.0, "skipped"),
                              make_case(stay, "tests/test_stay.py", 1.0)])
    after = commit_without(repo, "sub/tests/test_gone.py")
    row = applied("R001", gone, kind="dead-target", dead_target="sub/src/gone.py")
    value = make_ledger(repo, [row], base_tree=base.tree, baseline_run=run_id)
    sides = Sides(side(repo, {gone, stay}, tree_hash=base.tree, folder="sub"),
                  side(repo, {stay}, tree_hash=after.tree, folder="sub"))
    assert reconcile(sides, value, 1, repo.place) == []
    typo = make_ledger(repo, [dict(row, dead_target="sub/src/gone.py::gone_fnuc")], base_tree=base.tree,
                       baseline_run=run_id)
    assert texts(reconcile(sides, typo, 1, repo.place)) == [
        "the name gone_fnuc is not a whole word in sub/tests/test_gone.py, so the dead target is not linked to the test"]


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


def test_ids_accepts_a_before_that_differs_from_the_expected_only_in_the_run_folder(repo, here):
    before = start(repo, [shape_row()])
    assert git(repo.repo, "diff", "--name-only", repo.base_commit, "HEAD") == "docs/test-diet/2026-11-27-trim/ledger.json"
    after = apply_batch(repo, 1, drop_shape(repo))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 0, result.stderr
    assert result.stderr.splitlines() == ["jacked tests: batch 1 checked; commit the ledger and its baseline evidence "
                                          "docs/test-diet/2026-11-27-trim/baseline.json before the next collect."]
    value = read_ledger(repo)
    assert value["batches"] == {"1": {"before": store.read_collection(repo.store, before).tree.tree,
                                      "after": store.read_collection(repo.store, after).tree.tree,
                                      "before_ref": before, "after_ref": after}}
    assert value["id_command_sha"] == tree.command_sha(lister(), folder=".")


def test_ids_refuses_a_before_that_differs_outside_the_run_folder(repo, here):
    write_ledger(repo, make_ledger(repo, [shape_row()]))
    (repo.top / "README.md").write_bytes(b"changed\n")
    commit_all(repo.repo, "the ledger and a change")
    before = collect_id()
    after = apply_batch(repo, 1, drop_shape(repo))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["jacked tests: the tree of --before differs from base_tree outside the run "
                                          "files: 1 path, such as README.md"]


def test_the_after_ref_of_the_last_batch_is_a_valid_before(repo, here):
    second = make_row("R002", SUBTRACTS, kind="shape", batch=2)
    before = start(repo, [shape_row(), second])
    after = apply_batch(repo, 1, drop_shape(repo))
    assert check_ids(before, after, ledger_file(repo)).exit_code == 0
    commit_all(repo.repo, "the ledger of batch 1")

    def drop_subtracts():
        path = repo.top / "tests" / "test_calc.py"
        text = path.read_bytes().replace(b"def test_subtracts():\n    assert sub(3, 2) == 1\n", b"")
        path.write_bytes(text)

    later = apply_batch(repo, 2, drop_subtracts)
    result = check_ids(after, later, ledger_file(repo), batch=2)
    assert result.exit_code == 0, result.stderr
    assert set(read_ledger(repo)["batches"]) == {"1", "2"}
    assert read_ledger(repo)["batches"]["2"]["before_ref"] == after
    # The chain that ids wrote is a chain that ledger verify accepts: no problem of the ledger itself.
    # (The rows have no proofs, so their own lines are expected.)
    commit_all(repo.repo, "the ledger of batch 2")
    problems = ledger.verify_ledger(read_ledger(repo), repo.place)
    assert [p.text for p in problems if p.row is None] == []
    assert {p.row for p in problems} <= {"R001", "R002"}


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


@pytest.mark.parametrize("number", [0, -1])
def test_an_applied_row_with_a_batch_below_1_cannot_explain_a_removal(repo, here, number):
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


@pytest.mark.parametrize("case", ["added-rename", "added-cut", "edited-cut", "flipped-proposed"])
def test_a_later_commit_cannot_give_batch_1_a_row_that_explains_a_removal(repo, here, case):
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


@pytest.mark.parametrize("change", ["removed", "edited"])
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


_NOT_FULL = {"targeted": "it is a run of the kind targeted, not full", None: "it is a run with no kind, not full"}


@pytest.mark.parametrize("kind", ["targeted", None])
@pytest.mark.parametrize("flag", ["--before", "--after"])
def test_ids_refuses_a_run_ref_that_is_not_full_at_batch_1(repo, here, flag, kind):
    # Spec M1, its second half: the recorded kind of a run ref must be full. Ruling 40 is a second guard.
    first, second = _batch_with_run_refs(repo)
    before = _run_ref(repo, "20261127T100000", first, **({"kind": kind} if flag == "--before" else {}))
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE}, **({"kind": kind} if flag == "--after" else {}))
    data = ledger_file(repo).read_bytes()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    ref = before if flag == "--before" else after
    assert result.stderr.splitlines() == [
        f"jacked tests: {flag} {ref}: {_NOT_FULL[kind]}: each side of a batch is a run of the full gate (jacked "
        "tests run --kind full)"]
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_a_targeted_run_ref_at_a_later_batch(repo, here):
    rows = [shape_row(), make_row("R002", OLD, kind="dead-target", dead_target="skip", batch=2)]
    write_ledger(repo, make_ledger(repo, rows))
    commit, tree_hash = commit_all(repo.repo, "the ledger")
    first = _run_ref(repo, "20261127T100000", TreeId(commit=commit, tree=tree_hash, clean=True))

    def run_after(number: int, when: str, gone: set[str], edit, **kw) -> str:
        edit()
        value = read_ledger(repo)
        for row in value["rows"]:
            if row["batch"] == number:
                row["status"] = "applied"
        write_ledger(repo, value)
        commit, tree_hash = commit_all(repo.repo, f"batch {number}")
        return _run_ref(repo, when, TreeId(commit=commit, tree=tree_hash, clean=True), gone=gone, **kw)

    second = run_after(1, "20261127T110000", {SHAPE}, drop_shape(repo))
    assert check_ids(first, second, ledger_file(repo)).exit_code == 0
    commit_all(repo.repo, "the ledger of batch 1")
    third = run_after(2, "20261127T120000", {SHAPE, OLD}, lambda: git(repo.repo, "rm", "-q", "tests/test_old.py"),
                      kind="targeted")
    result = check_ids(second, third, ledger_file(repo), batch=2)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        f"jacked tests: --after {third}: it is a run of the kind targeted, not full: each side of a batch is a run "
        "of the full gate (jacked tests run --kind full)"]
    assert set(read_ledger(repo)["batches"]) == {"1"}


def test_two_run_refs_of_the_full_gate_pass_and_give_the_keeper_states(repo, here):
    first, second = _batch_with_run_refs(repo)
    before = _run_ref(repo, "20261127T100000", first)
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE})
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 0, result.stderr
    assert read_ledger(repo)["id_command_sha"] == "9a" * 32


@pytest.mark.parametrize("case", ["failed", "no-data", "tree-changed", "not-clean", "interrupted"])
def test_ids_refuses_a_run_ref_that_is_red_partial_or_of_a_changed_tree(repo, here, case):
    first, second = _batch_with_run_refs(repo)
    bad = {"failed": {"exit_code": 1}, "no-data": {"tests": None}, "tree-changed": {"tree_changed": True},
           "not-clean": {"clean": False}, "interrupted": {"interrupted": True}}[case]
    before = _run_ref(repo, "20261127T100000", first, **bad)
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE})
    data = ledger_file(repo).read_bytes()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"jacked tests: --before {before}: the run proves no tree: ")
    cause = {"failed": "its verdict is failed", "no-data": "its verdict is no-data",
             "tree-changed": "the gate changed the tree", "not-clean": "its tree has changes that are not committed",
             "interrupted": "the user stopped the run"}[case]
    assert line.endswith(cause)
    assert ledger_file(repo).read_bytes() == data


def test_ids_writes_the_batch_entry_only_on_a_pass(repo, here):
    before = start(repo, [shape_row()])
    after = apply_batch(repo, 1, lambda: (repo.top / "tests" / "test_shape.py").write_bytes(
        b"def test_shape_one():\n    assert True\n\n\ndef test_shape_two():\n    assert True\n"))
    data = ledger_file(repo).read_bytes()
    failed = check_ids(before, after, ledger_file(repo))
    assert failed.exit_code == 1
    assert has_line(failed, "R001: the row deletes the test tests/test_shape.py::test_shape_one")
    assert has_line(failed, "the test tests/test_shape.py::test_shape_two is new after batch 1")
    assert ledger_file(repo).read_bytes() == data
    assert "batches" not in json.loads(data) or json.loads(data)["batches"] == {}
    unknown = check_ids("20261127T100000000000Z-00000000", after, ledger_file(repo))
    assert unknown.exit_code == 1 and "is not a collection or a run in the history" in unknown.stderr
    assert ledger_file(repo).read_bytes() == data


def has_line(result, fragment: str) -> bool:
    return any(fragment in line for line in result.stderr.splitlines())


def test_ids_refuses_a_ledger_that_is_not_the_ledger_file_of_a_run_folder(repo, here):
    before = start(repo, [shape_row()])
    other = repo.top / "ledger.json"
    other.write_bytes(ledger_file(repo).read_bytes())
    for path in (other, repo.ledger_dir / "copy.json"):
        path.write_bytes(ledger_file(repo).read_bytes())
        result = check_ids(before, before, path)
        assert result.exit_code == 1 and "the ledger must be the file ledger.json of a run folder" in result.stderr


def test_ids_checks_the_name_of_the_ledger_before_it_reads_the_file(repo, here):
    # Quality F10: a file with another name is refused for its place, and its bytes are never read.
    before = start(repo, [shape_row()])
    odd = repo.ledger_dir / "notes.json"
    odd.write_bytes(b"this is not JSON")
    result = check_ids(before, before, odd)
    assert result.exit_code == 1
    assert "the ledger must be the file ledger.json of a run folder" in result.stderr
    assert "cannot be read" not in result.stderr


def test_a_batch_1_collection_of_one_file_lacks_the_baseline_ids(world):
    # Ruling 40 (spec M1, quality F11): a narrower selection hides each removal outside it.
    skipped = {OLD, "tests/test_keep.py::test_skipped_keeper"}
    narrow = BASE_IDS - {SUBJECT, SUBTRACTS}
    assert texts(check(world, narrow, narrow, [])) == [
        f"the before side of batch 1 lacks 2 test IDs of the baseline run, such as {SUBJECT}: use the selection of "
        "the full gate, because a narrower selection hides a removal"]
    assert check(world, narrow, narrow, [], batch=2) == []
    # The skipped tests of the baseline get their own line: a listing can omit them, so run refs see them.
    assert texts(check(world, BASE_IDS - skipped, BASE_IDS - skipped, [])) == [
        f"the before side of batch 1 lacks 2 test IDs that are skipped in the baseline run, such as {sorted(skipped)[0]}: a "
        "listing can omit a skipped test (a module that pytest skips at import, for example), so use the run IDs of "
        "the two gates as the refs (jacked tests run --kind full)"]


def _shapes_cases():
    """The cases of the captured pytest_shapes run, through the real reader (R2-16: no hand-built case)."""
    return read_junit(fixture_reports("pytest_shapes"), root=fixture_project("pytest_shapes"),
                      report_root=REPORT_ROOT).tests


def test_the_captured_module_skip_is_a_skipped_test_that_the_listing_omits():
    module = [case for case in _shapes_cases() if case.id == "tests/test_mod.py"]
    assert [(case.state, case.file) for case in module] == [("skipped", "tests/test_mod.py")]
    listed = listing.ids_from_listing("pytest", fixture_listing("pytest_shapes"), root=fixture_project("pytest_shapes"))
    assert "tests/test_mod.py" not in listed and "tests/test_ok.py::test_ok" in listed


def test_a_module_that_pytest_skips_at_import_needs_run_refs(world):
    # The captured shape (pytest_shapes, pytest 9.2.0): a module-level skip is a JUnit test with the ID of the
    # file, skipped, and the --collect-only -q listing has no line for it.
    module = "tests/test_mod.py"
    tests = [make_case(test_id, file, 1.0, state) for test_id, file, state in BASE_TESTS]
    captured = [case for case in _shapes_cases() if case.id == module]
    run_id = store_run(world.store, "20261127T090000", exit_code=0, tests=[*tests, *captured],
                       tree=world.base_tree, commit=world.base_commit, command_sha=GATE)
    problems = check(world, BASE_IDS, BASE_IDS, [], baseline_run=run_id)
    assert texts(problems) == [
        f"the before side of batch 1 lacks 1 test ID that is skipped in the baseline run, such as {module}: a "
        "listing can omit a skipped test (a module that pytest skips at import, for example), so use the run IDs of "
        "the two gates as the refs (jacked tests run --kind full)"]
    with_runs = Sides(side(world, [*BASE_IDS, module], states={}), side(world, [*BASE_IDS, module], states={}))
    assert reconcile(with_runs, make_ledger(world, [], baseline_run=run_id), 1, world.place) == []


def test_a_baseline_run_of_a_dotted_folder_matches_its_listing_at_batch_1(world):
    # R2-19, on the captured pytest_dotted run: the JUnit IDs of tests/api.v2/test_x.py are its listing IDs, so the
    # ruling 40 line does not blame a narrow selection (before the fix, the IDs kept the class name).
    project = fixture_project("pytest_dotted")
    dotted = [case for case in read_junit(fixture_reports("pytest_dotted"), root=project, report_root=REPORT_ROOT).tests
              if "test_x" in case.id]
    listed = [test_id for test_id in listing.ids_from_listing("pytest", fixture_listing("pytest_dotted"), root=project)
              if "test_x" in test_id]
    tests = [make_case(test_id, file, 1.0, state) for test_id, file, state in BASE_TESTS]
    run_id = store_run(world.store, "20261127T090000", exit_code=0, tests=[*tests, *dotted],
                       tree=world.base_tree, commit=world.base_commit, command_sha=GATE)
    before = [*BASE_IDS, *listed]
    assert len(listed) == 2 and check(world, before, before, [], baseline_run=run_id) == []


def test_ids_refuses_a_narrow_list_command_at_batch_1(repo, here):
    narrow = [sys.executable, "-c", "print('tests/test_shape.py::test_shape_one')"]
    write_ledger(repo, make_ledger(repo, []))
    commit_all(repo.repo, "the ledger")
    before = collect_id(*narrow)
    result = check_ids(before, before, ledger_file(repo))
    assert result.exit_code == 1
    shown = [test_id for test_id, _, state in BASE_TESTS if state != "skipped" and test_id != SHAPE]
    assert has_line(result, f"the before side of batch 1 lacks {len(shown)} test IDs of the baseline run")
    assert has_line(result, "the before side of batch 1 lacks 2 test IDs that are skipped in the baseline run")


@pytest.mark.parametrize("edit", ["new-row", "batch", "status"])
def test_ids_refuses_rows_that_are_not_the_rows_of_the_after_commit(repo, here, edit):
    # Ruling 40 (quality F10, spec M5): ids checks the rows of the committed batch, never an edit after it.
    rows = [shape_row(), make_row("R002", SUBTRACTS, kind="shape", batch=2)]
    before = start(repo, rows)
    after = apply_batch(repo, 1, drop_shape(repo))
    value = read_ledger(repo)
    if edit == "new-row":
        value["rows"].append(make_row("R009", OLD, kind="shape", batch=1, status="applied"))
    elif edit == "batch":
        value["rows"][1]["batch"] = 1
    else:
        value["rows"][1]["status"] = "applied"
    write_ledger(repo, value)
    data = ledger_file(repo).read_bytes()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, "the rows of the ledger are not the rows of the ledger in the tree of --after")
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_an_after_tree_with_no_ledger(repo, here):
    before = start(repo, [shape_row()])
    name = ledger_file(repo).relative_to(repo.top).as_posix()
    exclude = repo.repo / ".git" / "info" / "exclude"
    kept = exclude.read_bytes() if exclude.exists() else b""
    git(repo.repo, "rm", "-q", "--cached", name)
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_bytes(kept + f"/{name}\n".encode())
    drop_shape(repo)()
    git(repo.repo, "commit", "-q", "-m", "batch 1 with no ledger")
    after = collect_id()
    exclude.write_bytes(kept)
    commit_all(repo.repo, "the ledger again")
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, "the tree of --after holds no ledger.json in the run folder")


def test_a_gate_in_a_subfolder_matches_its_deleted_test_file_from_the_top(repo, here, monkeypatch):
    (repo.top / "sub" / "tests").mkdir(parents=True)
    (repo.top / "sub" / "tests" / "test_x.py").write_bytes(b"def test_a():\n    pass\n\n\ndef test_b():\n    pass\n")
    (repo.top / "sub" / "tests" / "test_y.py").write_bytes(b"def test_c():\n    pass\n")
    base_commit, base_tree = commit_all(repo.repo, "a subfolder gate")
    # The baseline: a run of the gate in sub, which names its files from sub.
    cases = [make_case("tests/test_x.py::test_a", "tests/test_x.py", 0.1),
             make_case("tests/test_x.py::test_b", "tests/test_x.py", 0.1),
             make_case("tests/test_y.py::test_c", "tests/test_y.py", 0.1)]
    baseline_run = store_run(repo.store, "20261127T080000", exit_code=0, tests=cases, tree=base_tree,
                             commit=base_commit, command_sha=GATE, folder="sub")
    rows = [make_row("R001", "tests/test_x.py::test_a", kind="shape", batch=1),
            make_row("R002", "tests/test_x.py::test_b", kind="shape", batch=1)]
    write_ledger(repo, make_ledger(repo, rows, base_tree=base_tree, baseline_run=baseline_run))
    commit_all(repo.repo, "the ledger")
    monkeypatch.chdir(repo.top / "sub")
    before = collect_id()
    assert store.read_collection(repo.store, before).folder == "sub"
    git(repo.repo, "rm", "-q", "sub/tests/test_x.py")
    value = read_ledger(repo)
    for row in value["rows"]:
        row["status"] = "applied"
    write_ledger(repo, value)
    commit_all(repo.repo, "batch 1")
    after = collect_id()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 0, result.stderr


# --------------------------------------------------------------------------- the gaps of spec M6 and quality F8


def test_ids_refuses_a_batch_2_before_that_differs_from_the_after_of_batch_1(repo, here):
    _batch_1_done(repo)
    keep = repo.top / "tests" / "test_keep.py"
    keep.write_bytes(keep.read_bytes() + b"\n# a change between the batches\n")
    commit_all(repo.repo, "a change between the batches")
    moved = collect_id()
    later = apply_batch(repo, 2, drop_subtracts(repo))
    result = check_ids(moved, later, ledger_file(repo), batch=2)
    assert result.exit_code == 1
    assert has_line(result, "the tree of --before differs from the after tree of batch 1 outside the run files: "
                            "1 path, such as tests/test_keep.py")


def test_an_added_id_that_only_an_earlier_batch_names_is_a_problem(world):
    # Ruling 3, its added-ID half: the renamed_to of a row of batch 1 is history at batch 2.
    early = applied("R001", SUBTRACTS, mark="retain", kind=None, renamed_to=[NEW], batch=1)
    assert has(check(world, BASE_IDS, BASE_IDS | {NEW}, [early], batch=2), None, f"the test {NEW} is new after batch 2")


def test_a_batch_that_removes_the_keeper_of_an_earlier_row_is_a_problem(world):
    # Quality F8 (b): the keeper of a covered cut of batch 1 must stay after batch 2. This also kills the
    # mutant "counted_rows reads only batch N".
    first = applied("R001", SUBTRACTS, kind="covered", keeper=KEEPER, batch=1)
    second = applied("R002", KEEPER, kind="shape", keeper=None, batch=2)
    problems = check(world, BASE_IDS - {SUBTRACTS}, BASE_IDS - {SUBTRACTS, KEEPER}, [first, second], batch=2)
    assert texts(problems, "R001") == [f"the keeper {KEEPER} is not in the tests after batch 2"]


@pytest.mark.parametrize("case", ["planned", "earlier", "not-retain"])
def test_a_restore_needs_an_applied_retain_row_of_the_batch(world, case):
    over = {"planned": {"status": "planned", "batch": 2}, "earlier": {"status": "applied", "batch": 1},
            "not-retain": {"status": "applied", "batch": 2}}[case]
    row = make_row("R001", SHAPE, "fix" if case == "not-retain" else "retain", None,
                   restore_reason="it guards a real bug", **over)
    assert has(check(world, BASE_IDS - {SHAPE}, BASE_IDS, [row], batch=2), None, f"the test {SHAPE} is new after batch 2")


@pytest.mark.parametrize("case", ["failed", "no-data", "tree-changed"])
def test_ids_refuses_an_after_run_ref_that_is_red_or_partial(repo, here, case):
    # Quality F8 (a): the bad run is the after side, the realistic case (a red after gate).
    first, second = _batch_with_run_refs(repo)
    bad = {"failed": {"exit_code": 1}, "no-data": {"tests": None}, "tree-changed": {"tree_changed": True}}[case]
    before = _run_ref(repo, "20261127T100000", first)
    after = _run_ref(repo, "20261127T110000", second, gone={SHAPE}, **bad)
    data = ledger_file(repo).read_bytes()
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"jacked tests: --after {after}: the run proves no tree: ")
    assert ledger_file(repo).read_bytes() == data


def test_ids_refuses_a_batch_that_deletes_production_code(repo, here):
    before = start(repo, [])
    after = apply_batch(repo, 1, lambda: git(repo.repo, "rm", "-q", "src/calc.py"))
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, "batch 1 deletes src/calc.py, a file that holds no test: a run never deletes production code")


def test_a_ref_that_names_a_collection_and_a_run_is_refused(repo):
    run_id = store_run(repo.store, "20261127T100000", exit_code=0, tests=[make_case(SHAPE, "tests/test_shape.py", 1)],
                       tree=repo.base_tree, commit=repo.base_commit, command_sha=GATE)
    store.write_collection(repo.store, store.Collection(
        id=run_id, created="2026-11-27T10:00:00+00:00", runner="pytest", folder=".", command_sha=GATE,
        tree=TreeId(commit=repo.base_commit, tree=repo.base_tree, clean=True), ids=(SHAPE,)))
    with pytest.raises(RefError, match="it names a collection and a run of the history"):
        id_set(repo.store, run_id)


@pytest.mark.parametrize("runner", ["unknown", None])
def test_a_run_ref_whose_runner_is_not_known_is_refused(repo, runner):
    # R4-6: a run with no --runner whose JUnit root names no runner (ids.detect_runner gives "unknown") skipped the
    # pytest guards of ids (the rootdir check, the in-source rule). Such a run is no ref.
    from tests._testdiet import store_run as _store_run

    run_id = _store_run(repo.store, "20261127T100000", exit_code=0, tests=[make_case(SHAPE, "tests/test_shape.py", 1)],
                        tree=repo.base_tree, commit=repo.base_commit, command_sha=GATE, runner=runner or "unknown")
    if runner is None:
        meta_path = next(Path(repo.store, "runs").glob(f"{run_id}.meta.json"))
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["runner"] = None
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(RefError, match="its runner is not known"):
        id_set(repo.store, run_id)


def test_ids_refuses_an_after_ref_whose_tree_is_not_in_the_repository(repo, here):
    before = start(repo, [shape_row()])
    real = store.read_collection(repo.store, before)
    ghost = store.Collection(id=history.new_run_id(), created=real.created, runner="pytest", folder=".",
                             command_sha=real.command_sha, tree=TreeId(commit="ab" * 20, tree="cd" * 20, clean=True),
                             ids=real.ids)
    store.write_collection(repo.store, ghost)
    result = check_ids(before, ghost.id, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, "the tree of --after is not in the repository")


# --------------------------------------------------------------------------- prune reaches the collections


def _old_collection(world: World, when: datetime) -> str:
    collection_id = history.new_run_id(when)
    store.write_collection(world.store, store.Collection(
        id=collection_id, created=when.isoformat(), runner="pytest", folder=".", command_sha=LIST_SHA,
        tree=TreeId(commit=world.base_commit, tree=world.base_tree, clean=True), ids=(SUBJECT,)))
    return collection_id


def test_prune_deletes_the_collections_before_the_date(repo, here):
    old = _old_collection(repo, datetime(2020, 1, 1, 8, tzinfo=timezone.utc))
    kept = collect_id()
    dry = invoke("prune", "--dry-run", "--before", "2021-01-01")
    assert dry.exit_code == 0
    assert f"would delete the collection {old}" in dry.stdout.splitlines()
    assert store.collection_ids(repo.store) == {old, kept}
    real = invoke("prune", "--before", "2021-01-01")
    assert real.exit_code == 0
    assert real.stdout.splitlines() == [f"deleted the collection {old}", "1 run stays in the history.",
                                        "1 collection stays in the history."]
    assert store.collection_ids(repo.store) == {kept}
    assert sorted(p.name for p in (repo.store / "collections").iterdir()) == sorted(
        [f"{kept}.ids.json.gz", f"{kept}.meta.json"])


def test_prune_collections_deletes_an_ids_file_with_no_meta_file_only_after_a_day(repo):
    young_id = history.new_run_id(datetime(2026, 11, 27, 9, tzinfo=timezone.utc))
    old_id = history.new_run_id(datetime(2026, 11, 20, 9, tzinfo=timezone.utc))
    folder = repo.store / "collections"
    folder.mkdir(parents=True)
    for name in (young_id, old_id):
        (folder / f"{name}.ids.json.gz").write_bytes(b"x")
    now = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
    assert history_prune.prune_collections(repo.store, now.date().replace(day=28), now=now) == [old_id]
    assert sorted(p.name for p in folder.iterdir()) == [f"{young_id}.ids.json.gz"]


def test_ids_reads_the_store_one_time_so_a_damaged_record_warns_one_time(repo, here):
    # Quality F4: id_set read the store for each ref, and the baseline read it again.
    before = start(repo, [shape_row()])
    after = apply_batch(repo, 1, drop_shape(repo))
    damaged = history.new_run_id()
    (repo.store / "runs" / f"{damaged}.meta.json").write_bytes(b"not json")
    result = check_ids(before, after, ledger_file(repo))
    assert result.exit_code == 0, result.stderr
    assert sum(damaged in line for line in result.stderr.splitlines()) == 1


def test_a_collection_whose_ids_file_is_not_gzip_is_damaged(repo):
    # Quality F6: gzip.BadGzipFile is an OSError, and read_collection says that it raises DamagedRecordError.
    found = _collection(repo, TreeId(commit=repo.base_commit, tree=repo.base_tree, clean=True), [SHAPE], "pytest")
    (repo.store / "collections" / f"{found}.ids.json.gz").write_bytes(b"x")
    with pytest.raises(history.DamagedRecordError):
        store.read_collection(repo.store, found)


def test_a_damaged_collection_is_not_a_ref(repo, here):
    collection_id = start(repo, [])
    meta = repo.store / "collections" / f"{collection_id}.meta.json"
    value = json.loads(meta.read_bytes())
    value["count"] = 99
    meta.write_bytes(json.dumps(value).encode("ascii"))
    with pytest.raises(history.DamagedRecordError):
        store.read_collection(repo.store, collection_id)
    result = check_ids(collection_id, collection_id, ledger_file(repo))
    assert result.exit_code == 1
    assert has_line(result, f"--before {collection_id}: its collection cannot be read (DamagedRecordError")


def test_a_collection_that_prune_cannot_delete_gives_exit_1_and_one_line(repo, here, monkeypatch):
    kept = collect_id()

    def refuse(store_path, before, *, now=None, dry_run=False):
        raise history_prune.PruneError([], [(f"{kept}.meta.json", "PermissionError")])

    monkeypatch.setattr(history_prune, "prune_collections", refuse)
    result = invoke("prune", "--before", "2099-01-01")
    assert result.exit_code == 1
    assert f"jacked tests: cannot delete {kept}.meta.json (PermissionError)" in result.stderr.splitlines()
    assert "1 collection stays in the history." in result.stdout.splitlines()


# --------------------------------------------------------------------------- a pytest gate whose rootdir is a folder


_SUB_GATE = {"sub/pytest.ini": b"[pytest]\n",
             "sub/tests/test_x.py": (b"def test_a():\n    pass\n\n\nclass TestGroup:\n"
                                     b"    def test_b(self):\n        pass\n"),
             "sub/tests/test_y.py": b"import pytest\n\n\n@pytest.mark.parametrize('n', [1, 2])\n"
                                    b"def test_c(n):\n    pass\n"}
_SUB_ARGS = ("-p", "no:cacheprovider", "-p", "no:randomly")
_NEW_FILE = {"sub/tests/test_new.py": b"def test_n():\n    pass\n"}


def _sub_gate(repo, monkeypatch, name: str):
    """Write the files of the scenario ``name`` that the tree does not hold yet, and give the captured JUnit file of
    the real pytest gate in sub (its rootdir there) to jacked tests run. Return the meta and the cases of the run."""
    files = CAPTURE_SCENARIOS[name][0].files
    for file_name in set(files) - set(_SUB_GATE):
        (repo.top / file_name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / file_name).write_bytes(files[file_name])
    monkeypatch.chdir(repo.top / "sub")
    (path, code), = captured("pytest_configs", name)
    (repo.top.parent / "captured.xml").write_bytes(path.read_bytes())
    result = invoke("run", "--kind", "full", "--runner", "pytest", "--", *REPLAY, str(repo.top.parent / "captured.xml"),
                    "{junit}", str(code))
    assert result.exit_code == 0, result.stderr
    meta = next(history.iter_runs(repo.store))
    return meta, history.load_tests(repo.store, meta.id).tests


def test_a_pytest_gate_whose_rootdir_is_a_subfolder_records_the_ids_of_its_listing(repo, here, monkeypatch):
    for name, data in _SUB_GATE.items():
        (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / name).write_bytes(data)
    commit_all(repo.repo, "a pytest gate with its rootdir in sub")
    meta, cases = _sub_gate(repo, monkeypatch, "sub-gate-run")
    assert (meta.folder, meta.verdict, meta.tree_changed, meta.tree.clean) == ("sub", "passed", False, True)
    listed = store.read_collection(repo.store, collect_id(*_replayed_listing(repo, "sub-gate-list"))).ids
    assert sorted(case.id for case in cases) == sorted(listed) == [
        "tests/test_x.py::TestGroup::test_b", "tests/test_x.py::test_a", "tests/test_y.py::test_c[1]",
        "tests/test_y.py::test_c[2]"]
    # The file is as pytest names it, the input of the one resolver (ruling 36).
    assert all(case.file == file_of("pytest", case.id) for case in cases)
    resolved = resolve_files(repo.top, meta.tree.tree, "sub", {case.file for case in cases})
    assert resolved == {"tests/test_x.py": "sub/tests/test_x.py", "tests/test_y.py": "sub/tests/test_y.py"}


def test_a_pytest_gate_in_a_subfolder_with_a_new_file_that_is_not_committed_records_its_listing_ids(
        repo, here, monkeypatch):
    for name, data in _SUB_GATE.items():
        (repo.top / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.top / name).write_bytes(data)
    commit_all(repo.repo, "a pytest gate with its rootdir in sub")
    # The recorded tree of a dirty work tree holds the new file through the objects of the run.
    meta, cases = _sub_gate(repo, monkeypatch, "sub-gate-new-file-run")
    assert (meta.folder, meta.tree.clean) == ("sub", False)
    assert "tests/test_new.py::test_n" in {case.id for case in cases}
    # No case keeps a class-name ID (tests.test_new::test_n): each one is path::name, as the listing prints it.
    assert all(case.id.startswith("tests/") and ".py::" in case.id for case in cases), sorted(c.id for c in cases)
    assert len(cases) == 5


def test_a_recorded_tree_that_git_cannot_list_gives_one_line_and_no_file(repo, capsys):
    from jacked.testdiet.treefiles import TreeView

    view = TreeView(repo.top, "ab" * 20, "sub")
    assert view.find("tests/test_x.py") is None and view.paths == frozenset()
    lines = [line for line in capsys.readouterr().err.splitlines() if "cannot be listed" in line]
    assert len(lines) == 1 and "keeps its class name in its ID" in lines[0]


# --------------------------------------------------------------------------- the captures

#: name: the steps of its capture (tests/fixtures/testdiet/capture_runs.py, the family pytest_configs). The tests of
#: the configs read the listing of a real pytest from the capture. test_the_captures_are_the_runs_of_these_configs
#: fails when a project or the pytest version is not the one of the capture, and the live test runs real pytest on
#: one config of each behavior.
CAPTURE_SCENARIOS = {**_config_scenarios(), **_gate_scenarios()}


def test_the_captures_are_the_runs_of_these_configs():
    assert stale_scenarios("pytest_configs", CAPTURE_SCENARIOS) == []


@pytest.mark.parametrize("name", ["real-pytest.ini", "real-pytest.ini-inline-hash", "refused-pytest.toml-text",
                                  "doctest-glob-md"])
def test_live_real_pytest_gives_the_captured_listing(tmp_path, name):
    # The live contract test: one config of each behavior (python_files, an inline comment of iniconfig, a config
    # that pytest refuses, a doctest glob of addopts) runs real pytest, and its listing is the listing of the capture.
    assert live_mismatches("pytest_configs", CAPTURE_SCENARIOS, [name], tmp_path) == []
