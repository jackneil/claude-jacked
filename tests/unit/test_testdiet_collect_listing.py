"""Tests moved from test_testdiet_collect.py, as they were.

The sections: the line number of a listing error; file_of; collect; ruling 42: nextest JSON listing.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from jacked.testdiet import history, listing, store, tree
from jacked.testdiet.idset import Sides
from jacked.testdiet.junit import read_junit
from jacked.testdiet.ledger_model import file_of
from jacked.testdiet.model import ListingError
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import (
    REPORTS,
    REPORT_ROOT,
    fixture_listing,
    fixture_project,
    fixture_reports,
    provenance,
    tree_of,
)
from tests.unit.test_testdiet_ledger import make_ledger

from tests.unit import test_testdiet_collect as _base
from tests.unit.test_testdiet_collect import (
    BASE_IDS,
    SHAPE,
    _batch_with_run_refs,
    _run_ref,
    check_ids,
    collect_id,
    has_line,
    invoke,
    ledger_file,
    lister,
    side,
    texts,
)

#: The fixtures of test_testdiet_collect.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
here = _base.here
repo = _base.repo
world = _base.world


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
