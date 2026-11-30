"""``jacked tests affected`` on a real git repository: what counts as changed, and the ``-- CMD`` run.

The matching rules of one test file are doctests of ``jacked.testdiet.affected``.
These tests prove what only git can: a commit since the base, a change that
is not committed, a deletion and an untracked file all count, the missing
``origin/HEAD`` falls back to HEAD, and ``-- CMD`` never runs with no path
(a bare ``pytest`` runs the whole suite) or when affected cannot choose (no
base, a changed test configuration): a subagent must never see a green exit
for tests that did not run.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from jacked.cli import main
from tests._testdiet import git, hermetic_git, make_repo, skip_or_fail_in_ci

_FILES = {
    "pkg/__init__.py": "",
    "pkg/old.py": "X = 1\n",
    "pkg/sub/__init__.py": "",
    "pkg/sub/mod.py": "A = 1\n",
    "pkg/sub/module.py": "B = 1\n",
    "data/web/update.html": "<p>one</p>\n",
    "tests/test_import.py": "import pkg.sub.mod\n",
    "tests/test_from_paren.py": "from pkg.sub import (\n    module,\n    mod,\n)\n",
    "tests/test_reads.py": 'PAGE = ROOT / "data" / "web" / "update.html"\n',
    "tests/test_module.py": "from pkg.sub.module import B\n",
    "tests/test_gone.py": "from pkg import old\n",
}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A base commit on main, then a feature branch: one commit, one edit, one deletion and one untracked test."""
    if shutil.which("git") is None:
        skip_or_fail_in_ci("this test drives the real git binary")
    hermetic_git(tmp_path, monkeypatch)
    path = make_repo(tmp_path / "repo")
    for name, text in _FILES.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_bytes(text.encode())
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    git(path, "checkout", "-q", "-b", "feature")
    (path / "pkg" / "sub" / "mod.py").write_bytes(b"A = 2\n")
    git(path, "commit", "-q", "-am", "change mod")
    (path / "data" / "web" / "update.html").write_bytes(b"<p>two</p>\n")
    (path / "pkg" / "old.py").unlink()
    (path / "tests" / "test_new.py").write_bytes(b"def test_new():\n    pass\n")
    monkeypatch.chdir(path)
    return path


def _invoke(*args: str):
    return CliRunner().invoke(main, ["tests", "affected", *args], catch_exceptions=False)


def test_affected_lists_the_tests_that_import_or_read_a_change_since_the_base(repo):
    result = _invoke("--base", "main")
    assert result.exit_code == 0, result.stderr
    assert result.stdout.splitlines() == [
        "tests/test_from_paren.py",  # from pkg.sub import (module,\n mod): the committed change
        "tests/test_gone.py",  # imports the deleted pkg/old.py
        "tests/test_import.py",
        "tests/test_new.py",  # untracked
        "tests/test_reads.py",  # reads the edited data/web/update.html through a pathlib join
    ]  # never tests/test_module.py: pkg.sub.module is not pkg.sub.mod
    assert result.stderr.splitlines() == ["jacked tests: 4 changed files, 5 affected test files"]


def test_affected_with_no_origin_head_uses_origin_main_else_only_the_changes_since_head(repo):
    result = _invoke()
    assert result.exit_code == 0, result.stderr
    # No remote branch at all: the committed change of pkg/sub/mod.py is not seen, so its importers are not listed.
    assert result.stdout.splitlines() == ["tests/test_gone.py", "tests/test_new.py", "tests/test_reads.py"]
    assert "none of origin/HEAD, origin/main and origin/master exists" in result.stderr
    result = _invoke("--", sys.executable, "-c", "raise SystemExit(9)")
    assert result.exit_code == 3  # with no base, -- CMD does not choose a partial list for a subagent

    # A clone with origin/main but no origin/HEAD (a clone made before the remote had a default branch).
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    result = _invoke()
    assert len(result.stdout.splitlines()) == 5 and "tests/test_import.py" in result.stdout
    assert "none of" not in result.stderr


def test_affected_refuses_a_base_that_is_not_a_commit(repo):
    result = _invoke("--base", "no-such-branch")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "no-such-branch" in result.stderr


def test_affected_runs_the_command_on_the_paths_and_never_with_none(repo, tmp_path):
    out = tmp_path / "argv.json"
    echo = ("import json, os, sys; "
            "open(sys.argv[1], 'w').write(json.dumps([os.getcwd(), sys.argv[2:]])); sys.exit(5)")
    (repo / "sub").mkdir()
    (repo / "sub" / "keep.txt").write_bytes(b"x\n")  # an untracked file that no test reads
    result = CliRunner().invoke(main, ["tests", "affected", "--base", "main", "--", sys.executable, "-c", echo,
                                       str(out)], catch_exceptions=False)
    assert result.exit_code == 5  # the exit code of CMD
    cwd, paths = json.loads(out.read_bytes())
    assert Path(cwd).resolve() == repo.resolve()
    assert paths == ["tests/test_from_paren.py", "tests/test_gone.py", "tests/test_import.py", "tests/test_new.py",
                     "tests/test_reads.py"]
    out.unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "all in")
    git(repo, "checkout", "-q", "-b", "next")
    (repo / "sub" / "keep.txt").write_bytes(b"y\n")
    result = CliRunner().invoke(main, ["tests", "affected", "--base", "feature", "--", sys.executable, "-c", echo,
                                       str(out)], catch_exceptions=False)
    assert result.exit_code == 0
    assert not out.exists()  # no affected test: the command never ran
    assert "the command does not run" in result.stderr


def test_a_changed_test_configuration_refuses_only_when_no_test_of_its_language_names_the_change(repo, tmp_path):
    out = tmp_path / "ran"
    run = ("--base", "feature", "--", sys.executable, "-c", f"open({str(out)!r}, 'w')")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "all in")
    git(repo, "checkout", "-q", "-b", "next")
    (repo / "web").mkdir()
    (repo / "web" / "package.json").write_bytes(b"{}\n")
    result = _invoke("--base", "feature", "--", sys.executable, "-m", "pytest", "-q")
    assert result.exit_code == 0 and "the command does not run" in result.stderr  # package.json is not pytest's
    (repo / "uv.lock").write_bytes(b"version = 1\n")  # a dependency change: no test names it, any test can break
    result = _invoke(*run)
    assert result.exit_code == 3 and not out.exists()
    assert "a test configuration changed (uv.lock" in result.stderr
    (repo / "pkg" / "sub" / "mod.py").write_bytes(b"A = 3\n")  # now tests name the change: they run, with a line
    result = _invoke(*run)
    assert result.exit_code == 0 and out.exists()
    assert "the main session's full gate covers the configuration" in result.stderr


def test_a_command_that_names_its_own_test_paths_never_runs(repo):
    # pytest tests runs the whole suite whatever affected adds: the governor sends subagents here, so it must refuse.
    result = _invoke("--base", "main", "--", sys.executable, "-m", "pytest", "tests", "-n", "auto")
    assert result.exit_code == 3
    assert "CMD names its own test paths (tests)" in result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe starts a .cmd program on Windows only")
def test_a_path_that_cmd_exe_would_read_refuses_instead_of_a_green_run(repo, tmp_path):
    (repo / "tests" / "test_a&b.py").write_bytes(b"def test_x():\n    pass\n")
    program = tmp_path / "runner.cmd"
    program.write_bytes(b"@exit /b 0\r\n")
    result = _invoke("--base", "main", "--", str(program))
    assert result.exit_code == 3
    assert "tests/test_a&b.py" in result.stderr


def test_a_runner_gets_only_the_test_files_of_its_language(repo):
    from jacked.testdiet import affected

    (repo / "web").mkdir()
    (repo / "web" / "update.test.mts").write_bytes(b'const page = "data/web/update.html";\n')
    everything = affected.select(repo, "main")
    assert "web/update.test.mts" in everything.tests
    python_only = affected.select(repo, "main", "py")
    assert "web/update.test.mts" not in python_only.tests and "tests/test_reads.py" in python_only.tests
