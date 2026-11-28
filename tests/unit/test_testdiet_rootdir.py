"""The rootdir check of a pytest listing, with a real pytest (rulings 48 (b) and 49).

Each case builds a repository, runs a real ``pytest --collect-only -q``
through ``jacked tests collect`` from the gate folder, and reads the line.
pytest takes its rootdir from the first pytest config on the path up from
its arguments, from a ``pyproject.toml`` with no pytest table, from a
``setup.py``, or from ``--rootdir`` (``_pytest.config.findpaths`` of the
pinned pytest). These are the round 3 probes and the lead's ambiguity case.
"""

from __future__ import annotations

import shutil
import sys

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import store, tree
from tests._testdiet import hermetic_git, make_repo
from tests.unit.test_testdiet_ledger import commit_all

TEST = b"def test_one():\n    pass\n"
BARE = b'[project]\nname = "sample"\n'
TAIL = "; collect stores nothing and never guesses an ID across two rootdirs."


def _shift(home: str, folder: str, name: str, why: str) -> str:
    return (f"the pytest IDs name their files from {home}, not from the gate folder {folder} (such as {name}): {why}, "
            f"so run the gate from {home}{TAIL}")


def _from(config: str) -> str:
    return f"pytest took its rootdir from {config}"


#: A monorepo: the top and the package packages/a (with a pyproject.toml) each hold tests/test_x.py.
MONOREPO = {"pytest.ini": b"[pytest]\n", "tests/test_x.py": TEST, "packages/a/pyproject.toml": BARE,
            "packages/a/tests/test_x.py": TEST}

#: name: (the gate folder, the files of the tree, the pytest arguments, the line of collect)
REFUSED = {
    "config-below": (".", {"tests/pytest.ini": b"[pytest]\n", "tests/test_a.py": TEST}, ["tests"],
                     _shift("tests", ".", "test_a.py", _from("tests/pytest.ini"))),
    "bare-pyproject-below": (".", {"tests/pyproject.toml": BARE, "tests/test_a.py": TEST}, ["tests"],
                             _shift("tests", ".", "test_a.py", _from("tests/pyproject.toml"))),
    "setup-py-below": (".", {"tests/setup.py": b"", "tests/test_a.py": TEST}, ["tests"],
                       _shift("tests", ".", "test_a.py", _from("tests/setup.py"))),
    "config-above": ("mid/sub", {"mid/pytest.ini": b"[pytest]\n", "mid/sub/tests/test_a.py": TEST}, [],
                     _shift("mid", "mid/sub", "sub/tests/test_a.py", _from("mid/pytest.ini"))),
    "bare-pyproject-above": ("mid/sub", {"mid/pyproject.toml": BARE, "mid/sub/tests/test_a.py": TEST}, [],
                             _shift("mid", "mid/sub", "sub/tests/test_a.py", _from("mid/pyproject.toml"))),
    "rootdir-option": (".", {"tests/test_a.py": TEST}, ["--rootdir", "tests", "tests"],
                       _shift("tests", ".", "test_a.py", "pytest took that folder as its rootdir (the options "
                                                         "--rootdir and -c can do this)")),
    "ambiguous": (".", {"test_a.py": TEST, "tests/test_a.py": TEST, "tests/pyproject.toml": BARE}, ["tests"],
                  "the pytest IDs are ambiguous: each file resolves from the gate folder . (or the top) and from "
                  "tests (such as test_a.py), and pytest can take tests as its rootdir (tests/pyproject.toml); "
                  "collect stores nothing and never guesses an ID across two rootdirs. Run the gate from tests, or "
                  "give it a selection that names a file outside tests."),
    # The fail-closed side of the per-listing check: a one-file listing of the monorepo resolves from the top and from
    # packages/a, so its rootdir is not known, and collect refuses it.
    "monorepo-one-file": (".", MONOREPO, ["--import-mode=importlib", "tests"],
                          "the pytest IDs are ambiguous: each file resolves from the gate folder . (or the top) and "
                          "from packages/a (such as tests/test_x.py), and pytest can take packages/a as its rootdir "
                          "(packages/a/pyproject.toml); collect stores nothing and never guesses an ID across two "
                          "rootdirs. Run the gate from packages/a, or give it a selection that names a file outside "
                          "packages/a."),
}

#: name: (the gate folder, the files of the tree, the pytest arguments): collect stores each one.
STORED = {
    "no-config": (".", {"tests/test_a.py": TEST}, ["tests"]),
    "config-in-the-gate-folder": ("proj", {"proj/pytest.ini": b"[pytest]\n", "proj/tests/test_a.py": TEST}, []),
    "config-below-run-from-it": ("tests", {"tests/pytest.ini": b"[pytest]\n", "tests/test_a.py": TEST}, []),
    "ambiguous-run-from-the-marker": ("tests", {"test_a.py": TEST, "tests/test_a.py": TEST,
                                                "tests/pyproject.toml": BARE}, []),
    # A monorepo: the top and a package hold tests/test_x.py. The listing also names packages/a/tests/test_x.py
    # from the top, so packages/a cannot be the rootdir of this listing.
    "monorepo-at-the-top": (".", MONOREPO, ["--import-mode=importlib"]),
}


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("the rootdir tests drive the real git binary")
    hermetic_git(tmp_path, monkeypatch)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")  # a real pytest writes no __pycache__ into the tree
    return tmp_path


def _collect(scratch, monkeypatch, shape):
    folder, files, args = shape
    top = make_repo(scratch / "repo")
    for path, data in files.items():
        (top / path).parent.mkdir(parents=True, exist_ok=True)
        (top / path).write_bytes(data)
    commit_all(top, "the shape")
    monkeypatch.chdir(top / folder)
    argv = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
            *args]
    result = CliRunner().invoke(main, ["tests", "collect", "--runner", "pytest", "--", *argv],
                                catch_exceptions=False)
    return result, tree.store_dir(tree.work_tree_top(top))


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_collect_refuses_a_listing_that_pytest_named_from_another_rootdir(scratch, monkeypatch, name):
    folder, files, args, line = REFUSED[name]
    result, store_path = _collect(scratch, monkeypatch, (folder, files, args))
    assert result.exit_code == 1, result.stderr
    assert result.stderr.splitlines() == [f"jacked tests: {line}"], result.stderr
    assert store.collection_ids(store_path) == set()


@pytest.mark.parametrize("name", sorted(STORED))
def test_collect_stores_a_listing_that_one_rootdir_names(scratch, monkeypatch, name):
    result, store_path = _collect(scratch, monkeypatch, STORED[name])
    assert result.exit_code == 0, result.stderr
    assert len(store.collection_ids(store_path)) == 1


def test_collect_refuses_a_test_file_that_git_does_not_track(scratch, monkeypatch):
    # Ruling 49: pytest collects a test file in a gitignored folder, and ids cannot track a file that is not in the
    # tree, so collect refuses the listing.
    top = make_repo(scratch / "repo")
    (top / ".gitignore").write_bytes(b"gen/\n")
    commit_all(top, "ignore gen/")
    (top / "gen").mkdir()
    (top / "gen" / "test_g.py").write_bytes(TEST)
    monkeypatch.chdir(top)
    argv = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
            "gen"]
    result = CliRunner().invoke(main, ["tests", "collect", "--runner", "pytest", "--", *argv],
                                catch_exceptions=False)
    assert result.exit_code == 1, result.stderr
    assert result.stderr.splitlines() == [
        "jacked tests: the file gen/test_g.py of a pytest ID is not in the tree, from the gate folder . or from any "
        "other folder, so collect stores nothing: ids checks only a test file that git tracks (a test file in a "
        "gitignored folder, for example, is not in the tree)."], result.stderr
    assert store.collection_ids(tree.store_dir(tree.work_tree_top(top))) == set()
