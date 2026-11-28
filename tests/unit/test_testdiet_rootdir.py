"""The rootdir check of a pytest listing and of a pytest run, with the output of a real pytest (rulings 48 (b) and 49).

Each case builds a repository and gives the output of a real ``pytest --collect-only -q`` (or the JUnit file of a
real pytest run) from the gate folder to ``jacked tests collect`` (or ``jacked tests run``), and reads the line.
pytest takes its rootdir from the first pytest config on the path up from
its arguments, from a ``pyproject.toml`` with no pytest table, from a
``setup.py``, or from ``--rootdir`` (``_pytest.config.findpaths`` of the
pinned pytest). These are the round 3 probes and the lead's ambiguity case.

The outputs are captures of real pytest runs of each shape (``CAPTURE_SCENARIOS``,
tests/fixtures/testdiet/captures/rootdir). test_the_captures_are_the_runs_of_these_shapes fails when a shape or the
pytest version is not the one of the capture, and the live test runs real pytest on one shape of each behavior.
"""

from __future__ import annotations

import json
import shutil

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import listing, pytest_rootdir, store, tree
from tests._testdiet import hermetic_git, make_repo
from tests._testdiet_captures import PRINT, REPLAY, Step, captured, live_mismatches, stale_scenarios
from tests._testdiet_rules import DATA_TOP, no_processes
from tests.unit.test_testdiet_ledger import commit_all

TEST = b"def test_one():\n    pass\n"
BARE = b'[project]\nname = "sample"\n'
TAIL = "; collect stores nothing and never guesses an ID across two rootdirs."
#: Ruling 51: the consequence of the same line for a run.
RUN_TAIL = "; jacked tests ids does not accept this run as a ref and never guesses an ID across two rootdirs."
CLASS_TEST = TEST + b"\n\nclass TestGroup:\n    def test_two(self):\n        pass\n"
#: R5-1: two module-level skips. JUnit gives each one classname="" and the dotted module as its name, so the recorder
#: gives the ID tests/test_imp.py, with no "::". That is no empty file part.
MODULE_SKIPS = {"tests/test_imp.py": b"import pytest\npytest.importorskip('no_such_module_td7')\n\n" + TEST,
                "tests/test_skipmod.py": b"import pytest\npytest.skip('off', allow_module_level=True)\n\n" + TEST,
                "tests/test_ok.py": TEST}


def _shift(home: str, folder: str, name: str, why: str, tail: str = TAIL) -> str:
    return (f"the pytest IDs name their files from {home}, not from the gate folder {folder} (such as {name}): {why}, "
            f"so run the gate from {home}{tail}")


def _from(config: str) -> str:
    return f"pytest took its rootdir from {config}"


#: A test file in a folder whose name starts with a dot.
DOT_FOLDER = {".ci/test_a.py": CLASS_TEST}
#: A monorepo: the top and the package packages/a (with a pyproject.toml) each hold tests/test_x.py.
MONOREPO = {"pytest.ini": b"[pytest]\n", "tests/test_x.py": TEST, "packages/a/pyproject.toml": BARE,
            "packages/a/tests/test_x.py": TEST}

#: R4-3: the line of an ID whose file part is empty. R5-8: it names each cause, with no blame (a plugin item too).
EMPTY = ("a pytest ID has a file part that is not a path in the work tree (it is empty): the cause can be the option -c "
         "or --rootdir (a rootdir that does not hold the file), or a plugin item that has no file{tail}")
OUTSIDE = {"a/pytest.ini": b"[pytest]\n", "b/test_x.py": TEST}
#: R5-8: a plugin item of the session has no file, so pytest lists it as ::plugin_item.
PLUGIN_ITEM = {"tests/test_ok.py": TEST, "tests/conftest.py": (
    b"import pytest\n\n\nclass SessionItem(pytest.Item):\n    def runtest(self):\n        pass\n\n\n"
    b"def pytest_collection_modifyitems(session, config, items):\n"
    b"    items.append(SessionItem.from_parent(session, name='plugin_item'))\n")}

#: name: (the gate folder, the files of the tree, the pytest arguments, the line of collect)
REFUSED = {
    # R4-3, the reviewer's probe: -c or --rootdir names a rootdir that does not hold the file, so the ID is ::test_one.
    "config-option-outside": (".", OUTSIDE, ["-c", "a/pytest.ini", "b/test_x.py"], EMPTY.format(tail=TAIL)),
    "rootdir-option-outside": (".", OUTSIDE, ["--rootdir=a", "b/test_x.py"], EMPTY.format(tail=TAIL)),
    "plugin-item-with-no-file": (".", PLUGIN_ITEM, ["tests"], EMPTY.format(tail=TAIL)),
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
    # The file is in two folders: the line names the one with a marker file, and counts the other.
    "shift-with-a-second-copy": (".", {"tests/pyproject.toml": BARE, "tests/test_a.py": TEST, "docs/test_a.py": TEST},
                                 ["tests"],
                                 "the pytest IDs name their files from tests (or 1 other folder), not from the gate "
                                 "folder . (such as test_a.py): pytest took its rootdir from tests/pyproject.toml, so "
                                 f"run the gate from tests{TAIL}"),
    # A marker folder strictly above the gate folder: pytest takes mid as its rootdir, and the ID sub/tests/test_a.py
    # also resolves from the top (ruling 36), which would be the wrong file.
    "ambiguous-above": ("mid/sub", {"mid/pytest.ini": b"[pytest]\n", "mid/sub/tests/test_a.py": TEST,
                                    "sub/tests/test_a.py": TEST}, [],
                        "the pytest IDs are ambiguous: each file resolves from the gate folder mid/sub (or the top) "
                        "and from mid (such as sub/tests/test_a.py), and pytest can take mid as its rootdir "
                        "(mid/pytest.ini); collect stores nothing and never guesses an ID across two rootdirs. Run "
                        "the gate from mid, or give it a selection that names a file outside mid."),
    # A doctest text file is a pytest test file too: its ID names it from the rootdir as well.
    "doctest-text-file-below": (".", {"tests/pytest.ini": b"[pytest]\n", "tests/test_doc.txt": b">>> 1 + 1\n2\n"},
                                ["tests"], _shift("tests", ".", "test_doc.txt", _from("tests/pytest.ini"))),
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
    # Ruling 36: the config is at the top only, so pytest names each file from the top, with the gate folder prefix.
    # A tox.ini with no pytest section is not a marker: pytest cannot take tests as its rootdir from it.
    "a-tox-ini-is-not-a-marker": (".", {"test_a.py": TEST, "tests/test_a.py": TEST, "tests/tox.ini": b"[tox]\n"},
                                  ["test_a.py"]),
    "config-at-the-top-gate-in-a-folder": ("proj", {"pytest.ini": b"[pytest]\n", "proj/tests/test_a.py": TEST}, []),
    # The top is not a marker folder, though it holds a pyproject.toml and the same relative path.
    "the-top-is-not-a-marker": ("proj", {"pyproject.toml": BARE, "tests/test_a.py": TEST,
                                         "proj/pytest.ini": b"[pytest]\n", "proj/tests/test_a.py": TEST}, []),
    "module-level-skips": (".", MODULE_SKIPS, ["tests"]),
    # F1 of the review: a real folder whose name starts with a dot is a path in the tree, not an empty file part.
    "dot-folder": (".", DOT_FOLDER, [".ci"]),
}


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("the rootdir tests drive the real git binary")
    hermetic_git(tmp_path, monkeypatch)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")  # a real pytest writes no __pycache__ into the tree
    return tmp_path


LIST_ARGS = ("--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:randomly")
RUN_ARGS = ("-q", "-p", "no:cacheprovider", "-p", "no:randomly")
#: A file that pytest collects in a gitignored folder.
UNTRACKED = {".gitignore": b"gen/\n", "gen/test_g.py": TEST}


def _scenarios() -> dict[str, list[Step]]:
    found = {f"collect-{name}": [Step(files, (*LIST_ARGS, *args), "stdout", folder)]
             for name, (folder, files, args, *_) in {**REFUSED, **STORED}.items()}
    found["collect-untracked"] = [Step(UNTRACKED, (*LIST_ARGS, "gen"), "stdout")]
    found.update({f"run-{name}": [Step(files, (*RUN_ARGS, *args, "--junitxml={junit}"))]
                  for name, (files, args, _) in RUNS.items()})
    return found


def _captured(name: str) -> tuple[bytes, int]:
    path, code = captured("rootdir", name)[0]
    return path.read_bytes(), code


def _collect(scratch, monkeypatch, shape, name: str):
    """Commit the files of ``shape``, and give the captured listing of ``name`` to jacked tests collect."""
    folder, files, _ = shape
    top = make_repo(scratch / "repo")
    for path, data in files.items():
        (top / path).parent.mkdir(parents=True, exist_ok=True)
        (top / path).write_bytes(data)
    commit_all(top, "the shape")
    monkeypatch.chdir(top / folder)
    listing, code = _captured(name)
    (scratch / "captured.txt").write_bytes(listing)
    result = CliRunner().invoke(main, ["tests", "collect", "--runner", "pytest", "--", *PRINT,
                                       str(scratch / "captured.txt"), str(code)], catch_exceptions=False)
    return result, tree.store_dir(tree.work_tree_top(top))


def _listing_line(name: str) -> str | None:
    """The rootdir line of the captured listing ``name`` of ``REFUSED`` or ``STORED``, on its files in memory.

    The listing goes through the parser of collect (``listing.ids_from_listing``) and ``pytest_rootdir.listing_line``
    reads the files of the shape (with the README.md of ``make_repo``): no git and no process.
    """
    folder, files, _, *_ = {**REFUSED, **STORED}[name]
    text, _ = _captured(f"collect-{name}")
    found = listing.ids_from_listing("pytest", text.decode("utf-8"), root=DATA_TOP)
    return pytest_rootdir.listing_line({"README.md": b"sample\n", **files}, folder, pytest_rootdir.id_files(found),
                                       str(DATA_TOP))


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_the_rootdir_check_refuses_a_listing_that_pytest_named_from_another_rootdir(name, monkeypatch):
    no_processes(monkeypatch)
    assert _listing_line(name) == REFUSED[name][3]


@pytest.mark.parametrize("name", sorted(STORED))
def test_the_rootdir_check_accepts_a_listing_that_one_rootdir_names(name, monkeypatch):
    no_processes(monkeypatch)
    assert _listing_line(name) is None


@pytest.mark.parametrize("name", ["config-below", "ambiguous", "config-option-outside"])
def test_collect_refuses_a_listing_that_pytest_named_from_another_rootdir(scratch, monkeypatch, name):
    # The flow of collect on a real tree; the data tests above hold each shape of REFUSED and STORED.
    folder, files, args, line = REFUSED[name]
    result, store_path = _collect(scratch, monkeypatch, (folder, files, args), f"collect-{name}")
    assert result.exit_code == 1, result.stderr
    assert result.stderr.splitlines() == [f"jacked tests: {line}"], result.stderr
    assert store.collection_ids(store_path) == set()


@pytest.mark.parametrize("name", ["config-in-the-gate-folder", "dot-folder"])
def test_collect_stores_a_listing_that_one_rootdir_names(scratch, monkeypatch, name):
    result, store_path = _collect(scratch, monkeypatch, STORED[name], f"collect-{name}")
    assert result.exit_code == 0, result.stderr
    assert len(store.collection_ids(store_path)) == 1


def test_collect_refuses_a_test_file_that_git_does_not_track(scratch, monkeypatch):
    # Ruling 49: pytest collects a test file in a gitignored folder, and ids cannot track a file that is not in the
    # tree, so collect refuses the listing.
    top = make_repo(scratch / "repo")
    (top / ".gitignore").write_bytes(UNTRACKED[".gitignore"])
    commit_all(top, "ignore gen/")
    (top / "gen").mkdir()
    (top / "gen" / "test_g.py").write_bytes(UNTRACKED["gen/test_g.py"])
    monkeypatch.chdir(top)
    listing, code = _captured("collect-untracked")
    (scratch / "captured.txt").write_bytes(listing)
    result = CliRunner().invoke(main, ["tests", "collect", "--runner", "pytest", "--", *PRINT,
                                       str(scratch / "captured.txt"), str(code)], catch_exceptions=False)
    assert result.exit_code == 1, result.stderr
    assert result.stderr.splitlines() == [
        "jacked tests: the file gen/test_g.py of a pytest ID is not in the tree, from the gate folder . or from any "
        "other folder, so collect stores nothing: ids checks only a test file that git tracks (a test file in a "
        "gitignored folder, for example, is not in the tree)."], result.stderr
    assert store.collection_ids(tree.store_dir(tree.work_tree_top(top))) == set()


def _tree_of(scratch, files: dict) -> tuple:
    top = make_repo(scratch / "repo")
    for path, data in files.items():
        (top / path).parent.mkdir(parents=True, exist_ok=True)
        (top / path).write_bytes(data)
    return top, commit_all(top, "the shape")[1]


def _count_cat_file(monkeypatch) -> list:
    calls = []
    real = tree.git

    def counting(cwd, *args, **kwargs):
        if args[:1] == ("cat-file",):
            calls.append(args)
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(tree, "git", counting)
    return calls


def test_a_stored_listing_reads_no_config_of_a_folder_that_resolves_none_of_its_files(scratch, monkeypatch):
    # Every pytest collect runs this check. A folder with a config name that does not resolve each file of the
    # listing is not read with git: before, each candidate folder cost up to 7 git cat-file calls.
    from jacked.testdiet import pytest_rootdir

    files = {"tests/test_a.py": TEST}
    for index in range(5):
        files.update({f"packages/p{index}/pyproject.toml": BARE, f"packages/p{index}/tox.ini": b"[tox]\n",
                      f"packages/p{index}/setup.cfg": b"[tool:pytest]\n"})
    top, tree_hash = _tree_of(scratch, files)
    calls = _count_cat_file(monkeypatch)
    assert pytest_rootdir.listing_problem(top, tree_hash, ".", {"tests/test_a.py"}) is None
    assert calls == []


def test_the_refusal_line_reads_a_config_only_in_a_folder_with_a_config_name(scratch, monkeypatch):
    # The file of the ID is in six folders: five with no config name and one with only a setup.py. The line names the
    # setup.py folder and reads no config with git.
    from jacked.testdiet import pytest_rootdir

    files = {f"copy{index}/test_a.py": TEST for index in range(5)}
    files.update({"tests/setup.py": b"", "tests/test_a.py": TEST})
    top, tree_hash = _tree_of(scratch, files)
    calls = _count_cat_file(monkeypatch)
    line = pytest_rootdir.listing_problem(top, tree_hash, ".", {"test_a.py"})
    assert line == ("the pytest IDs name their files from tests (or 5 other folders), not from the gate folder . "
                    "(such as test_a.py): pytest took its rootdir from tests/setup.py, so run the gate from tests"
                    f"{TAIL}")
    assert calls == []


def test_a_listing_with_no_file_part_gives_no_line(scratch):
    from jacked.testdiet import pytest_rootdir

    top, tree_hash = _tree_of(scratch, {"tests/pyproject.toml": BARE, "tests/test_a.py": TEST})
    assert pytest_rootdir.listing_problem(top, tree_hash, ".", set()) is None


# --------------------------------------------------------------------------- ruling 51: run refs

#: name: (the files of the tree, the pytest arguments, the line of run or None)
RUNS = {
    "shifted": ({"tests/pytest.ini": b"[pytest]\n", "tests/test_a.py": CLASS_TEST}, ["tests"],
                _shift("tests", ".", "test_a.py", _from("tests/pytest.ini"), RUN_TAIL)),
    "ambiguous": ({"test_a.py": TEST, "tests/test_a.py": CLASS_TEST, "tests/pyproject.toml": BARE}, ["tests"],
                  "the pytest IDs are ambiguous: each file resolves from the gate folder . (or the top) and from "
                  "tests (such as test_a.py), and pytest can take tests as its rootdir (tests/pyproject.toml); "
                  "jacked tests ids does not accept this run as a ref and never guesses an ID across two rootdirs. "
                  "Run the gate from tests, or give it a selection that names a file outside tests."),
    # The dotted module is a file below two other folders: pytest's rootdir is one of them, which the report cannot
    # show, so the run is refused too, and the line counts the other folder.
    "shifted-two-folders": ({"tests/pytest.ini": b"[pytest]\n", "tests/test_a.py": CLASS_TEST, "other/test_a.py": TEST},
                            ["tests"],
                            "the pytest IDs name their files from tests (or 1 other folder), not from the gate "
                            "folder . (such as test_a.py): pytest took its rootdir from tests/pytest.ini, so run the "
                            f"gate from tests{RUN_TAIL}"),
    # R4-4: every test file is in a folder with a dot in its name. The class name api.v2.test_x is found again with
    # the R2-19 rule (treefiles.dotted_paths): before, a plain "/" join looked for api/v2/test_x.py and found nothing.
    "shifted-dotted-folder": ({"tests/pytest.ini": b"[pytest]\n", "tests/api.v2/test_x.py": CLASS_TEST}, ["tests"],
                              _shift("tests", ".", "api.v2/test_x.py", _from("tests/pytest.ini"), RUN_TAIL)),
    # R4-3: JUnit gives an empty class name (test_one) and ".TestGroup" for a class.
    "config-option-outside": ({"a/pytest.ini": b"[pytest]\n", "b/test_x.py": CLASS_TEST},
                              ["-c", "a/pytest.ini", "b/test_x.py"], EMPTY.format(tail=RUN_TAIL)),
    # The advisor's probe of R5-1: with functions only, JUnit gives the ID test_one (no "::", and no file part), and
    # since bdb1f384 it resolved to no file, so the run got no line. A plugin item of the session does the same.
    "config-option-outside-functions-only": ({"a/pytest.ini": b"[pytest]\n", "b/test_x.py": TEST},
                                             ["-c", "a/pytest.ini", "b/test_x.py"], EMPTY.format(tail=RUN_TAIL)),
    "plugin-item-with-no-file": (PLUGIN_ITEM, ["tests"], EMPTY.format(tail=RUN_TAIL)),
    "one-rootdir": ({"tests/test_a.py": CLASS_TEST}, ["tests"], None),
    "module-level-skips": (MODULE_SKIPS, ["tests"], None),
    # F1 of the review: the test file is in a real folder whose name starts with a dot.
    "dot-folder": (DOT_FOLDER, [".ci"], None),
    # R5-4: a function with the name of its module gives the JUnit ID test_a::test_a in a shifted run. It is no
    # doctest text item (the tree holds no file test_a), so the line is the shift line, not "not in the tree".
    "shifted-function-named-as-its-module": ({"tests/pytest.ini": b"[pytest]\n",
                                              "tests/test_a.py": b"def test_a():\n    pass\n"}, ["tests"],
                                             _shift("tests", ".", "test_a.py", _from("tests/pytest.ini"), RUN_TAIL)),
}

LEDGER = ('{{"version": 1, "scope": "full", "base_tree": "{tree}", "gate_command_sha": null, "baseline_run": null, '
          '"id_command_sha": null, "coverage": null, "areas": {{}}, "failing_sets": [], "batches": {{}}, "rows": []}}\n')


def _run_gate(scratch, monkeypatch, name: str, kind: tuple = ("--kind", "full")):
    """Commit the files of ``RUNS[name]`` and a ledger, then give the captured JUnit file of the real pytest run of
    that shape to jacked tests run --kind full."""
    top, tree_hash = _tree_of(scratch, RUNS[name][0])
    (top / "docs" / "test-diet" / "r1").mkdir(parents=True)
    (top / "docs" / "test-diet" / "r1" / "ledger.json").write_text(LEDGER.format(tree=tree_hash), encoding="utf-8")
    commit_all(top, "the ledger")
    monkeypatch.chdir(top)
    report, code = _captured(f"run-{name}")
    (scratch / "captured.xml").write_bytes(report)
    argv = [*REPLAY, str(scratch / "captured.xml"), "{junit}", str(code)]
    result = CliRunner().invoke(main, ["tests", "run", *kind, "--runner", "pytest", "--", *argv],
                                catch_exceptions=False)
    return argv, result


@pytest.mark.parametrize("name", sorted(RUNS))
def test_a_full_pytest_run_gets_the_rootdir_check_and_is_still_recorded(scratch, monkeypatch, name):
    # Ruling 51: the run keeps the gate result and its record (seen and the history read it), and prints the line.
    line = RUNS[name][2]
    argv, result = _run_gate(scratch, monkeypatch, name)
    assert result.exit_code == 0, result.stderr
    lines = result.stderr.splitlines()
    assert any(text.startswith("jacked tests: recorded ") for text in lines), result.stderr
    found = [text for text in lines if "rootdir" in text]
    assert found == ([] if line is None else [f"jacked tests: {line}"]), result.stderr
    # seen is unchanged: the tree passed this gate command, whatever the rootdir of pytest was.
    seen = CliRunner().invoke(main, ["tests", "seen", "--", *argv], catch_exceptions=False)
    assert seen.exit_code == 0, seen.stderr


@pytest.mark.parametrize("name", ["shifted", "plugin-item-with-no-file"])
def test_ids_refuses_a_pytest_run_ref_with_the_line_of_the_rootdir_check(scratch, monkeypatch, name):
    # ids reads the line of the same check as run (test_a_full_pytest_run_gets_the_rootdir_check_and_is_still_recorded
    # gives the line of each shape of RUNS): one shift and one ID with no file part.
    line = RUNS[name][2]
    _, result = _run_gate(scratch, monkeypatch, name)
    run_id = next(text.split()[3].rstrip(",") for text in result.stderr.splitlines()
                  if text.startswith("jacked tests: recorded "))
    ids = CliRunner().invoke(main, ["tests", "ids", "--before", run_id, "--after", run_id, "--ledger",
                                    "docs/test-diet/r1/ledger.json", "--batch", "1"], catch_exceptions=False)
    assert ids.exit_code == 1, ids.stderr
    for flag in ("--before", "--after"):
        assert f"jacked tests: {flag} {run_id}: {line}" in ids.stderr.splitlines(), ids.stderr


@pytest.mark.parametrize("name", ["module-level-skips", "dot-folder"])
def test_ids_accepts_a_run_with_no_rootdir_shift_as_a_ref(scratch, monkeypatch, name):
    # R5-1: since a4e0c8b4 an ID with no "::" (a module-level skip) counted as an empty file part, so the run got a
    # false -c / --rootdir line and ids refused it. Such a repository could never pass a batch. F1 of the review: a
    # file part in a real folder whose name starts with a dot (.ci/test_a.py) got the same false line.
    _, result = _run_gate(scratch, monkeypatch, name)
    run_id = next(text.split()[3].rstrip(",") for text in result.stderr.splitlines()
                  if text.startswith("jacked tests: recorded "))
    top = tree.work_tree_top(scratch / "repo")
    path = top / "docs" / "test-diet" / "r1" / "ledger.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    meta = store.run_meta(store.read_runs(tree.store_dir(top)), run_id)
    value.update(baseline_run=run_id, gate_command_sha=meta.command_sha, base_tree=meta.tree.tree)
    path.write_text(json.dumps(value) + "\n", encoding="utf-8")
    commit_all(top, "the baseline of the ledger")
    ids = CliRunner().invoke(main, ["tests", "ids", "--before", run_id, "--after", run_id, "--ledger",
                                    "docs/test-diet/r1/ledger.json", "--batch", "1"], catch_exceptions=False)
    assert ids.exit_code == 0, ids.stderr
    assert not [text for text in ids.stderr.splitlines() if "rootdir" in text], ids.stderr


def test_the_run_files_resolve_each_dotted_name_one_time(monkeypatch):
    # R5-9: named_below ran for each test ID, so a shifted run of a large class resolved one name many times.
    from jacked.testdiet import pytest_rootdir

    calls = []
    real = pytest_rootdir._DottedTree.named_below
    monkeypatch.setattr(pytest_rootdir._DottedTree, "named_below",
                        lambda self, dotted: calls.append(dotted) or real(self, dotted))
    test_ids = [f"test_a.TestGroup::test_{number}" for number in range(50)]
    assert pytest_rootdir._run_files({"tests/test_a.py": None}, test_ids) == {"test_a.py"}
    assert calls == ["test_a.TestGroup"]


def test_a_pytest_run_that_is_not_full_gets_no_rootdir_line(scratch, monkeypatch):
    # Only a full run can be a ref of ids, so only a full run gets the check (ruling 51).
    _, result = _run_gate(scratch, monkeypatch, "shifted", kind=())
    assert result.exit_code == 0, result.stderr
    assert not [text for text in result.stderr.splitlines() if "rootdir" in text], result.stderr


# --------------------------------------------------------------------------- R4-6: the config reads of pytest_files


def test_the_config_search_runs_git_only_for_a_config_file_that_the_tree_holds(scratch, monkeypatch):
    # R4-6, git cost: _folder_config read each of the 7 config names of each folder with git cat-file. Now the one
    # listing of the tree says which files exist. A monorepo of five packages with one config: one call.
    from jacked.testdiet import pytest_files

    files = {f"packages/p{index}/tests/test_x.py": TEST for index in range(5)}
    files["packages/p2/pytest.ini"] = b"[pytest]\n"
    top, tree_hash = _tree_of(scratch, files)
    calls = _count_cat_file(monkeypatch)
    for index in range(5):
        pytest_files.path_rules(top, tree_hash, ".", f"packages/p{index}/tests/test_x.py")
    assert [call[-1].split(":", 1)[1] for call in calls] == ["packages/p2/pytest.ini"]


def test_a_config_file_that_git_cannot_read_stops_the_check(scratch, monkeypatch):
    # R4-6, read errors: a config that the tree holds but git cannot read stops the check with one line. It never
    # falls back to the default patterns, which can be wider than the real config.
    from jacked.testdiet import pytest_files

    top, tree_hash = _tree_of(scratch, {"pytest.ini": b"[pytest]\npython_files = check_*.py\n",
                                        "tests/check_a.py": TEST})
    real = tree.git

    def failing(cwd, *args, **kwargs):
        if args[:2] == ("cat-file", "blob") and args[2].endswith(":pytest.ini"):
            return 128, b""
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(tree, "git", failing)
    with pytest.raises(pytest_files.ConfigReadError, match="git cannot read the pytest config pytest.ini"):
        pytest_files.file_rule(top, tree_hash, ".")


def test_a_config_that_git_cannot_read_gives_collect_one_line_and_no_store(scratch, monkeypatch):
    real = tree.git

    def failing(cwd, *args, **kwargs):
        if args[:2] == ("cat-file", "blob") and args[2].endswith(":tests/pytest.ini"):
            return 128, b""
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(tree, "git", failing)
    result, store_path = _collect(scratch, monkeypatch, REFUSED["config-below"][:3], "collect-config-below")
    assert result.exit_code == 1, result.stderr
    lines = result.stderr.splitlines()
    assert len(lines) == 1 and "git cannot read the pytest config tests/pytest.ini" in lines[0], result.stderr
    assert lines[0].endswith(", so collect stores nothing."), result.stderr
    assert store.collection_ids(store_path) == set()


# --------------------------------------------------------------------------- the captures

#: name: the steps of its capture (tests/fixtures/testdiet/capture_runs.py).
CAPTURE_SCENARIOS = _scenarios()


def test_the_captures_are_the_runs_of_these_shapes():
    assert stale_scenarios("rootdir", CAPTURE_SCENARIOS) == []


@pytest.mark.live_tool
@pytest.mark.parametrize("name", ["collect-config-below", "collect-config-option-outside", "collect-no-config",
                                  "run-shifted"])
def test_live_real_pytest_gives_the_captured_output(tmp_path, name):
    # The live contract test: one shape of each behavior (a rootdir from a config below the gate folder, an empty
    # file part, one rootdir, a shifted run) runs real pytest, and its cases are the cases of the capture.
    assert live_mismatches("rootdir", CAPTURE_SCENARIOS, [name], tmp_path) == []
