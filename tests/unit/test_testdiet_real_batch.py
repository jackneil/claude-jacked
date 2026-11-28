"""A batch of real pytest gates that deletes a file: a doctest text file, or a file under a config that git cannot read.

pytest collects a doctest text file as one item that has the file name as
its name: ``docs/test_a.txt::test_a.txt``. Its JUnit case has the class
name ``docs.test_a.txt``. Each case here builds a repository, runs a real
pytest gate before and after the batch (``jacked tests run`` or ``jacked
tests collect``), and runs ``jacked tests ids`` on the two refs. A file
that a doctest glob of the config names can go. A file that only a glob of
the gate command names cannot go: a record holds no command text. A config
that git cannot read stops the check of the batch (R4-6), and a full run
under such a config keeps its record and its exit code.
"""

from __future__ import annotations

import json
import shutil
import sys

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import store, tree
from tests._testdiet import hermetic_git, make_repo
from tests.unit.test_testdiet_ledger import commit_all, make_row

KEEP = b"def test_keep():\n    pass\n"
DOCTEST = b">>> 1 + 1\n2\n"
LEDGER = "docs/test-diet/r1/ledger.json"
#: The row is a cut, so ids writes the baseline evidence and its pass line names it.
CHECKED = ("jacked tests: batch 1 checked; commit the ledger and its baseline evidence docs/test-diet/r1/baseline.json "
           "before the next collect.")


def _in_source(path: str, shown: str) -> str:
    return (f"jacked tests: batch 1 deletes {path}, a file of pytest tests that no doctest glob names ({shown}): its "
            "tests are in-source unit tests, so it holds production code, and a batch edits it and never deletes it")


#: name: (the files of the tree, the doctest globs of the gate command, the deleted file, the last line of ids)
CASES = {
    # A glob of addopts names test_guide.txt, so the batch can delete it.
    "addopts-glob-names-it": ({"pytest.ini": b"[pytest]\naddopts = --doctest-glob=test*.txt\n"},
                              ["--doctest-glob=README.md"], "test_guide.txt", CHECKED),
    # Only the glob of the gate command names README.md, so it is in-source.
    "only-the-gate-glob-names-it": ({"pytest.ini": b"[pytest]\naddopts = --doctest-glob=test*.txt\n"},
                                    ["--doctest-glob=README.md"], "README.md",
                                    _in_source("README.md", "test*.txt of pytest.ini")),
    # pytest uses the default test*.txt only when no glob is given (_pytest/doctest.py:151). With *.rst in addopts,
    # only the glob of the gate command names test_guide.txt.
    "addopts-glob-replaces-the-default": ({"pytest.ini": b"[pytest]\naddopts = --doctest-glob=*.rst\n"},
                                          ["--doctest-glob=test*.txt"], "test_guide.txt",
                                          _in_source("test_guide.txt", "*.rst of pytest.ini")),
    # The default glob, and a file in a folder with a dot in its name: the JUnit class name docs.v2.test_guide.txt is
    # the file docs.v2/test_guide.txt, so the run IDs are the IDs of the listing.
    "default-glob-in-a-dotted-folder": ({}, [], "docs.v2/test_guide.txt", CHECKED),
}


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("these tests drive the real git binary")
    hermetic_git(tmp_path, monkeypatch)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")  # a real pytest writes no __pycache__ into the tree
    return tmp_path


def _ref(how: str, globs: list[str]) -> str:
    """Run a real pytest gate in the current folder (``run`` or ``collect``) and return the ID of its record."""
    base = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly", *globs]
    if how == "run":
        args = ["run", "--kind", "full", "--runner", "pytest", "--", *base, "--junitxml={junit}"]
    else:
        args = ["collect", "--runner", "pytest", "--", *base, "--collect-only"]
    result = CliRunner().invoke(main, ["tests", *args], catch_exceptions=False)
    assert result.exit_code == 0, result.stderr
    if how == "collect":
        return result.stdout.splitlines()[-1]
    return next(line.split()[3].rstrip(",") for line in result.stderr.splitlines()
                if line.startswith("jacked tests: recorded "))


def _batch(scratch, monkeypatch, spec: tuple, how: str, before_ids=None):
    """Commit the tree, run its baseline, commit the ledger, take the before ref, delete the file, apply, take the after ref.

    ``spec`` is (the files, the doctest globs of the gate, the deleted file, its test ID). ``before_ids`` runs just
    before ``jacked tests ids``.
    """
    files, globs, gone, test_id = spec
    top = make_repo(scratch / "repo")
    tree_files = {"tests/test_keep.py": KEEP, "README.md": DOCTEST, gone: DOCTEST, **files}
    for path, data in tree_files.items():
        (top / path).parent.mkdir(parents=True, exist_ok=True)
        (top / path).write_bytes(data)
    _, base_tree = commit_all(top, "the tree")
    monkeypatch.chdir(top)
    baseline = _ref("run", globs)  # the deleted-file rule reads the baseline run of base_tree
    gate = store.run_meta(store.read_runs(tree.store_dir(tree.work_tree_top(top))), baseline).command_sha
    row = make_row("R001", test_id, "delete", "the-past")
    ledger = {"version": 1, "scope": "full", "base_tree": base_tree, "gate_command_sha": gate, "baseline_run": baseline,
              "id_command_sha": None, "coverage": None, "areas": {}, "failing_sets": [], "batches": {},
              "rows": [row]}
    path = top / LEDGER
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(ledger, indent=1) + "\n", encoding="utf-8")
    commit_all(top, "the ledger")
    before = _ref(how, globs)
    (top / gone).unlink()
    row.update(status="applied", batch=1)
    path.write_text(json.dumps(ledger, indent=1) + "\n", encoding="utf-8")
    commit_all(top, "batch 1")
    after = _ref(how, globs)
    if before_ids is not None:
        before_ids()
    return CliRunner().invoke(main, ["tests", "ids", "--before", before, "--after", after, "--ledger", LEDGER,
                                     "--batch", "1"], catch_exceptions=False)


@pytest.mark.parametrize("name", sorted(CASES))
@pytest.mark.parametrize("how", ["run", "collect"])
def test_a_doctest_text_file_can_go_only_when_a_doctest_glob_of_the_config_names_it(scratch, monkeypatch, name, how):
    files, globs, gone, line = CASES[name]
    result = _batch(scratch, monkeypatch, (files, globs, gone, f"{gone}::{gone.rsplit('/', 1)[-1]}"), how)
    lines = result.stderr.splitlines()
    assert result.exit_code == (0 if line == CHECKED else 1), result.stderr
    assert line in lines, result.stderr


def _unreadable(monkeypatch, path: str) -> None:
    """From now on, ``git cat-file blob <tree>:<path>`` fails, as for a damaged object."""
    real = tree.git

    def failing(cwd, *args, **kwargs):
        if args[:2] == ("cat-file", "blob") and args[2].endswith(f":{path}"):
            return 128, b""
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(tree, "git", failing)


def test_ids_stops_the_check_of_a_batch_whose_pytest_config_git_cannot_read(scratch, monkeypatch):
    # R4-6, the advisor's check of b011a55d: the deleted-file rule reads the pytest config of the before tree. When
    # git cannot read it, reconcile stops with one line; it never falls back to the default patterns.
    spec = ({"pytest.ini": b"[pytest]\npython_files = test_*.py\n", "tests/test_gone.py": KEEP.replace(b"keep", b"gone")},
            [], "tests/test_gone.py", "tests/test_gone.py::test_gone")
    result = _batch(scratch, monkeypatch, spec, "run", lambda: _unreadable(monkeypatch, "pytest.ini"))
    assert result.exit_code == 1, result.stderr
    stopped = [line for line in result.stderr.splitlines() if "a check of the batch stopped" in line]
    assert len(stopped) == 1, result.stderr
    assert stopped[0].startswith("jacked tests: a check of the batch stopped (ConfigReadError: git cannot read the "
                                 "pytest config pytest.ini of the tree "), stopped
    assert stopped[0].endswith("), so batch 1 is not checked"), stopped


def test_a_full_run_under_a_pytest_config_that_git_cannot_read_keeps_its_record_and_its_exit_code(scratch, monkeypatch):
    # The rootdir check of a shifted run reads tests/pytest.ini for its line. When git cannot read it, the recorder
    # step fails with one line, the gate result and the record stay, and ids refuses the run as a ref.
    top = make_repo(scratch / "repo")
    for path, data in {"tests/pytest.ini": b"[pytest]\n", "tests/test_a.py": KEEP}.items():
        (top / path).parent.mkdir(parents=True, exist_ok=True)
        (top / path).write_bytes(data)
    _, base_tree = commit_all(top, "a shifted tree")
    (top / LEDGER).parent.mkdir(parents=True)
    (top / LEDGER).write_text(json.dumps({"version": 1, "scope": "full", "base_tree": base_tree, "gate_command_sha": None,
                                          "baseline_run": None, "id_command_sha": None, "coverage": None, "areas": {},
                                          "failing_sets": [], "batches": {}, "rows": []}) + "\n", encoding="utf-8")
    commit_all(top, "the ledger")
    monkeypatch.chdir(top)
    _unreadable(monkeypatch, "tests/pytest.ini")
    result = CliRunner().invoke(main, ["tests", "run", "--kind", "full", "--runner", "pytest", "--", sys.executable,
                                       "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly", "tests",
                                       "--junitxml={junit}"], catch_exceptions=False)
    assert result.exit_code == 0, result.stderr
    lines = result.stderr.splitlines()
    assert ("jacked tests: the recorder step 'check the pytest rootdir' failed (ConfigReadError). The gate result is "
            "not changed.") in lines, result.stderr
    run_id = next(line.split()[3].rstrip(",") for line in lines if line.startswith("jacked tests: recorded "))
    ids = CliRunner().invoke(main, ["tests", "ids", "--before", run_id, "--after", run_id, "--ledger", LEDGER,
                                    "--batch", "1"], catch_exceptions=False)
    assert ids.exit_code == 1
    for flag in ("--before", "--after"):
        assert any(line.startswith(f"jacked tests: {flag} {run_id}: git cannot read the pytest config "
                                   "tests/pytest.ini of the tree ")
                   and line.endswith(", so ids cannot check the rootdir of this run") for line in ids.stderr.splitlines()), ids.stderr
