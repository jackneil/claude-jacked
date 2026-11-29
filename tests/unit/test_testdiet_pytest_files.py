"""The test-file rule of a pytest gate, on config files in memory: no git, no store and no process.

``pytest_files.files_rule`` reads the config files of a project as pytest finds them, from the gate folder up to the
top, and ``files_rule`` gives the patterns of the test files. The real pytest output of each scenario is a capture
(tests/fixtures/testdiet/captures/pytest_configs); its stale test and its live test are in
test_testdiet_collect.py. The deletion rule over these patterns, on real trees, is in
test_testdiet_collect_configs.py.
"""

from __future__ import annotations

import pytest

from jacked.testdiet import deletions, pytest_files
from tests._testdiet_captures import captured
from tests._testdiet_rules import no_processes
from tests.unit.test_testdiet_collect import (
    CAPTURE_SCENARIOS,
    _REAL_CONFIGS,
    _REAL_NAMES,
    _REFUSED_CONFIGS,
    pytest_in_source,
)
from tests.unit.test_testdiet_collect_configs import doctest_in_source

#: The top of the work tree of each case: a checkout folder named repo, so a pattern can name it.
TOP = "/work/repo"


@pytest.fixture(autouse=True)
def _no_processes(monkeypatch):
    no_processes(monkeypatch)


def _scenario(name: str) -> tuple[dict[str, bytes], int, str]:
    """The files of the capture scenario ``name``, and the exit code and the output of its real pytest listing."""
    (step,), ((path, code),) = CAPTURE_SCENARIOS[name], captured("pytest_configs", name)
    return dict(step.files), code, path.read_text(encoding="utf-8")


@pytest.mark.parametrize("config", sorted(_REFUSED_CONFIGS))
def test_a_config_that_pytest_refuses_gives_the_default_and_says_that_it_cannot_be_read(config):
    # So the fail-closed default never stands for a config that a real gate runs with.
    name = config.split("-", 1)[0]
    files, code, output = _scenario(f"refused-{config}")
    assert code not in (0, 5), output
    rule = pytest_files.files_rule(files, "proj", TOP)
    assert rule.shown() == f"test_*.py *_test.py of the pytest default, because proj/{name} cannot be read"


@pytest.mark.parametrize("config", sorted(_REAL_CONFIGS))
def test_the_patterns_match_the_files_that_a_real_pytest_collects(config):
    # The lead's check of ruling 41: a real pytest run in the project decides which files it collects.
    files, _, output = _scenario(f"real-{config}")
    collected = {line.split("::", 1)[0] for line in output.splitlines() if "::" in line}
    assert collected, output
    rule = pytest_files.files_rule(files, "proj", TOP)
    assert {name for name in _REAL_NAMES if rule.is_test_file(f"proj/{name}")} == collected


@pytest.mark.parametrize("pattern", ["repo/*.py", "{top}/*.py", "repo/src/*.py"])
def test_a_pattern_that_names_production_code_through_the_checkout_folder_names_no_test_file(pattern):
    # The security review of 65925fc2: a pattern with "/" now matches the absolute path, as pytest does, so
    # "repo/*.py" (the folder of the checkout) names each .py file at the top. The production-name probe ran with
    # the top "/", so it kept that pattern, and calc.py became a test file that a batch can delete. The probe now
    # runs under the real top of the work tree, so such a pattern names no test file (it fails closed).
    files = {"pytest.ini": f"[pytest]\npython_files = {pattern.format(top=TOP)} test_*.py\n".encode()}
    rule = pytest_files.files_rule(files, ".", TOP)
    assert rule.patterns == ("test_*.py",), rule.patterns
    assert not rule.is_test_file("src/calc.py") and rule.is_test_file("tests/test_calc.py")


def test_the_doctest_glob_of_addopts_names_the_file_that_a_real_pytest_collects():
    # R3-4: a real pytest with --doctest-glob='*.md' in addopts gives README.md::README.md, and the rule names it.
    files, _, output = _scenario("doctest-glob-md")
    assert "README.md::README.md" in output.splitlines(), output
    rule = pytest_files.files_rule(files, "proj", TOP)
    assert rule.names("proj/README.md") and not pytest_files.FileRule(pytest_files.DEFAULT_PATTERNS,
                                                                          "d").names("proj/README.md")


def test_the_config_of_the_gate_folder_wins_over_the_config_above_it():
    files = {"pytest.ini": b"[pytest]\npython_files = top_*.py\n", "app/pytest.ini": b"[pytest]\npython_files = app_*.py\n"}
    assert pytest_files.files_rule(files, "app", TOP).shown() == "app_*.py of app/pytest.ini"
    assert pytest_files.files_rule(files, ".", TOP).shown() == "top_*.py of pytest.ini"
    assert pytest_files.files_rule(files, "app/sub", TOP).shown() == "app_*.py of app/pytest.ini"


def _deleted_lines(files: dict[str, bytes], folder: str, gone: str) -> list[str]:
    """The lines of the in-source rule for the deleted file ``gone`` of a gate in ``folder``, on ``files``."""
    rules = [(rule, "") for rule in pytest_files.files_path_rules(files, folder, gone, TOP)]
    return [problem.text for problem in deletions.in_source_problems(gone, rules, 1)]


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
def test_the_pytest_test_files_come_from_the_python_files_of_the_project_config(config, body, gone, shown):
    # Ruling 41: a .py file of pytest tests that no python_files pattern names is production code.
    assert _deleted_lines({config: body}, ".", gone) == ([] if shown is None else [pytest_in_source(gone, shown)])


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
def test_a_doctest_text_file_is_a_test_file_only_when_a_doctest_glob_names_it(config, gone, shown):
    files = {} if config is None else {"pytest.ini": config.encode()}
    assert _deleted_lines(files, ".", gone) == ([] if shown is None else [doctest_in_source(gone, shown)])


@pytest.mark.parametrize("gone,shown", [
    # Ruling 48 (a): a file is a test file only when every config from the gate folder down to its folder names it.
    ("proj/tests/test_b.py", "check_*.py test_check_*.py of proj/tests/pytest.ini"),
    ("proj/tests/check_a.py", "test_*.py *_test.py of the pytest default"),
    ("proj/tests/test_check_c.py", None),
    ("proj/other/test_d.py", None),

])
def test_each_config_on_the_path_from_the_gate_folder_must_name_the_file(gone, shown):
    files = {"proj/tests/pytest.ini": b"[pytest]\npython_files = check_*.py test_check_*.py\n"}
    assert _deleted_lines(files, "proj", gone) == ([] if shown is None else [pytest_in_source(gone, shown)])

