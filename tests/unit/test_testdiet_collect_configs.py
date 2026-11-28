"""Tests moved from test_testdiet_collect.py, as they were.

The sections: reconcile: the trees.
"""

from __future__ import annotations

import subprocess
from collections import Counter

import pytest

from jacked.testdiet import deletions, store
from jacked.testdiet.idset import IdSet, Sides, id_set
from jacked.testdiet.ledger_model import Check
from jacked.testdiet.model import TreeId
from jacked.testdiet.reconcile import reconcile
from tests._testdiet import make_case, store_run
from tests._testdiet_captures import captured
from tests.unit.test_testdiet_ledger import GATE, World, commit_all, make_ledger

from tests.unit import test_testdiet_collect as _base
from tests.unit.test_testdiet_collect import (
    CAPTURE_SCENARIOS,
    _REAL_CONFIGS,
    _REAL_NAMES,
    _REFUSED_CONFIGS,
    _TESTS_CONFIG,
    _collection,
    _deletion,
    _replayed_listing,
    applied,
    commit_without,
    has_line,
    invoke,
    pytest_in_source,
    texts,
)

#: The fixtures of test_testdiet_collect.py. pytest finds a fixture by its name in the module; an autouse
#: fixture applies here too.
_fixed_machine = _base._fixed_machine
here = _base.here
repo = _base.repo
world = _base.world


# --------------------------------------------------------------------------- reconcile: the trees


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
