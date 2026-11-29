"""The git processes of one ``jacked tests`` command, and the answers of ``tree.read_tree_id`` on each repository.

The count of git processes of one ``collect`` and one ``ids`` on a fixed shape is a ratchet: at most the measured count,
so a change that adds a git process fails, and a git before 2.34 (one more ``add`` for each tree read, with no
``--sparse``) can be one or two under it. ``read_tree_id`` reads the
identity of the work tree with one ``git rev-parse``; each other answer (no repository, a bare repository, no commit,
a git error) keeps its own result.
"""

from __future__ import annotations

import os
import subprocess

import pytest

from jacked.testdiet import gitproc, tree
from tests._testdiet import git, hermetic_git, make_repo
from tests.unit.test_testdiet_collect import (
    apply_batch,
    check_ids,
    invoke,
    ledger_file,
    lister,
    shape_row,
    start,
    write_ledger,
)
from tests.unit.test_testdiet_ledger import (
    blob,
    World,
    commit_all,
    covered_row,
    make_ledger,
    make_row,
    make_world,
    prove,
)

#: The most git processes of one collect of the default lister, and of one ids of a batch that cuts one test, measured
#: with git 2.54. They were 20 and 12: read_tree_id asked git four times, and ids asked three times for the common git
#: directory. Then 14 and 10; now one call gives the top and the common git directory, a tree read asks for the
#: sparse-checkout config only when a skip-worktree bit is set, and a chain link diffs before it checks the trees.
#: A git before 2.34 retries one add for each tree read, so it can run more: the pins allow that.
COLLECT_GITS = 11
IDS_GITS = 7
#: The most git processes of one ledger verify of a ledger with three proved rows (two covered cuts and one speed
#: row). It was 22: each blob, commit and tree of each proof had its own rev-parse. The fixed specs of the proofs now
#: come from one cat-file --batch-check in the command (gitproc.prefetch), and a found fixed spec is asked one time.
#: It was 12 before the changes of the collect pin.
VERIFY_GITS = 10


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    found = make_world(tmp_path, monkeypatch)
    monkeypatch.chdir(found.top)
    return found


def _git_processes(monkeypatch) -> list[list[str]]:
    """Record the argv of each git process that starts from now on."""
    seen: list[list[str]] = []
    real = subprocess.Popen.__init__

    def init(self, args, *rest, **options):
        argv = [os.fspath(arg) for arg in args] if isinstance(args, (list, tuple)) else [os.fspath(args)]
        if argv and os.path.basename(argv[0]).lower() in ("git", "git.exe"):
            seen.append(argv)
        return real(self, args, *rest, **options)

    monkeypatch.setattr(subprocess.Popen, "__init__", init)
    return seen


def _retries(seen: list[list[str]]) -> int:
    """The add calls with no ``--sparse`` that come after an add with it: the retry of a git before 2.34."""
    names = _names(seen)
    return sum(1 for before, now in zip(names, names[1:]) if before.startswith("add -A --sparse") and now == "add -A")


def _names(seen: list[list[str]]) -> list[str]:
    """The git subcommand of each process, for the message of a failed count."""
    names = []
    for argv in seen:
        rest = argv[1:]
        while rest and rest[0] in ("-C", "-c"):
            rest = rest[2:]
        names.append(" ".join(rest[:3]))
    return names


def test_one_collect_runs_a_fixed_number_of_git_processes(world, monkeypatch):
    seen = _git_processes(monkeypatch)
    result = invoke("collect", "--runner", "pytest", "--", *lister())
    assert result.exit_code == 0, result.stderr
    assert len(seen) - _retries(seen) <= COLLECT_GITS, "; ".join(_names(seen))


def test_one_ids_runs_a_fixed_number_of_git_processes(world, monkeypatch):
    before = start(world, [shape_row()])
    after = apply_batch(world, 1, lambda: git(world.repo, "rm", "-q", "tests/test_shape.py"))
    seen = _git_processes(monkeypatch)
    result = check_ids(before, after, ledger_file(world))
    assert result.exit_code == 0, result.stderr
    assert len(seen) - _retries(seen) <= IDS_GITS, "; ".join(_names(seen))


def test_one_ledger_verify_runs_at_most_a_fixed_number_of_git_processes(world, monkeypatch):
    rows = [covered_row(world), covered_row(world, "R002", id="tests/test_calc.py::test_subtracts"),
            prove(world, make_row("R003", "tests/test_shape.py::test_shape_one", mark="speed", kind=None),
                  subject="failed", after="failed", blobs={name: {"path": "tests/test_shape.py", "blob": blob(
                      world.repo, world.base_tree, "tests/test_shape.py")} for name in ("subject", "after")})]
    path = write_ledger(world, make_ledger(world, rows))
    commit_all(world.repo, "the ledger")
    ready = invoke("ledger", "verify", str(path))
    assert ready.exit_code == 0, ready.stderr
    seen = _git_processes(monkeypatch)
    result = invoke("ledger", "verify", str(path))
    assert result.exit_code == 0, result.stderr
    assert len(seen) <= VERIFY_GITS, "; ".join(_names(seen))


# --------------------------------------------------------------------------- the answers of read_tree_id


def test_read_tree_id_reads_a_clean_work_tree_with_one_git_process(tmp_path, monkeypatch):
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    head = git(top, "rev-parse", "HEAD"), git(top, "rev-parse", "HEAD^{tree}")
    seen = _git_processes(monkeypatch)
    found = tree.read_tree_id(top)
    names = _names(seen)
    assert found is not None and found.clean and (found.commit, found.tree) == head
    assert [name for name in names if name.startswith("rev-parse")] == [
        "rev-parse --is-bare-repository --path-format=absolute"], names


@pytest.mark.parametrize("shape", ["empty", "bare", "not-a-repository"])
def test_read_tree_id_gives_none_for_a_folder_with_no_commit_of_a_work_tree(tmp_path, monkeypatch, shape):
    hermetic_git(tmp_path, monkeypatch)
    folder = tmp_path / shape
    folder.mkdir()
    if shape != "not-a-repository":
        subprocess.run(["git", "init", "-q", *(["--bare"] if shape == "bare" else []), str(folder)], check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
    else:
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert tree.read_tree_id(folder) is None
    assert tree.tree_state(folder) == (None, "the repository has no commit, or it is a bare repository")


def test_read_tree_id_raises_when_git_cannot_give_the_paths_of_a_repository_with_a_commit(tmp_path, monkeypatch):
    # A git error is not "no commit": the paths of the index and the objects must come, or the read fails.
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    real = tree.git

    def failing(cwd, *args, **options):
        return (128, b"") if "--git-path" in args else real(cwd, *args, **options)

    monkeypatch.setattr(tree, "git", failing)
    with pytest.raises(tree.TreeError, match="git did not give the index path"):
        tree.read_tree_id(top)


def test_the_answers_of_a_command_scope_do_not_outlive_it(tmp_path, monkeypatch):
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    seen = _git_processes(monkeypatch)
    with tree.command_scope():
        assert tree.work_tree_top(top) == tree.work_tree_top(top / ".") and tree.common_dir(top) == tree.common_dir(top)
    assert len(seen) == 1, _names(seen)  # the call that gives the top gives the common git directory too
    tree.common_dir(top)
    tree.work_tree_top(top)
    assert len(seen) == 3, _names(seen)  # outside a command, each call asks git


def test_on_macos_each_git_call_starts_the_git_that_the_shim_runs(tmp_path, monkeypatch):
    # /usr/bin/git runs xcrun before git at each call; xcrun --find names that git one time for each process.
    direct = tmp_path / "git"
    direct.write_text("#!/bin/sh\n", encoding="ascii")
    direct.chmod(0o755)
    asked = []

    def xcrun(argv, **options):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=f"{direct}\n", stderr="")

    monkeypatch.setattr(gitproc, "_DIRECT", {})
    monkeypatch.setattr(gitproc, "_on_macos", lambda: True)
    monkeypatch.setattr(gitproc, "find_bin", lambda name: "/usr/bin/git")
    monkeypatch.setattr(gitproc.subprocess, "run", xcrun)
    assert gitproc.git_program() == gitproc.git_program() == str(direct)
    assert asked == [["/usr/bin/xcrun", "--find", "git"]]
    monkeypatch.setattr(gitproc, "find_bin", lambda name: "/opt/homebrew/bin/git")
    assert gitproc.git_program() == "/opt/homebrew/bin/git" and len(asked) == 1  # not the shim: as found

    # An xcrun that fails, or names no program, leaves the shim.
    for answer in (subprocess.CompletedProcess([], 1, stdout="", stderr="xcrun: error"),
                   subprocess.CompletedProcess([], 0, stdout=f"{tmp_path / 'missing'}\n", stderr="")):
        monkeypatch.setattr(gitproc, "_DIRECT", {})
        monkeypatch.setattr(gitproc, "find_bin", lambda name: "/usr/bin/git")
        monkeypatch.setattr(gitproc.subprocess, "run", lambda argv, answer=answer, **options: answer)
        assert gitproc.git_program() == "/usr/bin/git"


def test_the_count_leaves_out_the_add_retry_of_a_git_before_2_34(tmp_path, monkeypatch):
    # The argv of the add that read_tree_id runs, as git gets it; a git before 2.34 refuses --sparse, and tree.py runs
    # the same call with no --sparse. Only that retry is left out of the count.
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    seen = _git_processes(monkeypatch)
    tree.read_tree_id(top)
    sparse = next(argv for argv in seen if argv[-1] == "--sparse" and "add" in argv)
    retry = sparse[:-1]
    write = next(argv for argv in seen if "write-tree" in argv)
    assert _retries([sparse, retry, write]) == 1
    assert _retries([sparse, write]) == 0 and _retries([retry, write]) == 0


# --------------------------------------------------------------------------- the fixed specs of a command


def test_a_fixed_spec_that_names_an_object_is_asked_one_time_in_a_command(tmp_path, monkeypatch):
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    head = git(top, "rev-parse", "HEAD^{tree}")
    seen = _git_processes(monkeypatch)
    with tree.command_scope():
        assert tree.rev(top, f"{head}^{{tree}}") == tree.rev(top, f"{head}^{{tree}}") == head
        assert tree.rev(top, f"{'ab' * 20}^{{tree}}") is None and tree.rev(top, f"{'ab' * 20}^{{tree}}") is None
        assert tree.rev(top, "HEAD^{tree}") == tree.rev(top, "HEAD^{tree}") == head
    # One read of the found fixed spec; the missing spec and HEAD (not a fixed spec) are asked each time.
    assert len(seen) == 5, _names(seen)
    tree.rev(top, f"{head}^{{tree}}")
    assert len(seen) == 6, _names(seen)  # outside a command, each call asks git


def test_prefetch_reads_the_fixed_specs_with_one_process_and_keeps_only_the_found_ones(tmp_path, monkeypatch):
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    commit, head = git(top, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    readme = git(top, "rev-parse", "HEAD:README.md")
    specs = [f"{commit}^{{commit}}", f"{head}:README.md", f"{head}:no-such-file", "HEAD^{tree}"]
    seen = _git_processes(monkeypatch)
    tree.prefetch(top, specs)
    assert seen == []  # outside a command it does nothing
    with tree.command_scope():
        tree.prefetch(top, specs)
        assert [name.split()[0:2] for name in _names(seen)] == [["cat-file", "--batch-check=%(objectname)"]]
        assert tree.rev(top, f"{commit}^{{commit}}") == commit and tree.rev(top, f"{head}:README.md") == readme
        assert len(seen) == 1, _names(seen)
        assert tree.rev(top, f"{head}:no-such-file") is None  # not kept: rev asks git, and its error path runs
        assert len(seen) == 2, _names(seen)


def test_a_prefetch_that_git_refuses_keeps_nothing(tmp_path, monkeypatch):
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    commit, head = git(top, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    real = tree.git

    def failing(cwd, *args, **options):
        return (128, b"") if "cat-file" in args else real(cwd, *args, **options)

    with tree.command_scope():
        monkeypatch.setattr(gitproc, "git", failing)
        tree.prefetch(top, [f"{commit}^{{commit}}", f"{head}^{{tree}}"])
        monkeypatch.setattr(gitproc, "git", real)
        seen = _git_processes(monkeypatch)
        assert tree.rev(top, f"{head}^{{tree}}") == head
        assert len(seen) == 1, _names(seen)


def test_prefetch_never_reads_a_path_that_ends_in_a_carriage_return(tmp_path, monkeypatch):
    # git cat-file --batch-check drops a CR before the line end, so "<tree>:README.md\r" would give the object of
    # README.md. git rev-parse finds no such path. Such a spec is not a fixed spec: rev asks git each time.
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    head = git(top, "rev-parse", "HEAD^{tree}")
    with tree.command_scope():
        tree.prefetch(top, [f"{head}:README.md\r", f"{head}^{{tree}}"])
        assert tree.rev(top, f"{head}:README.md\r") is None



def test_prefetch_sends_a_name_that_is_not_utf8_as_its_bytes(tmp_path, monkeypatch):
    # git_name keeps a byte that is not UTF-8 as a lone surrogate; git needs the byte itself, as subprocess sends argv.
    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    head = git(top, "rev-parse", "HEAD^{tree}")
    with tree.command_scope():
        tree.prefetch(top, [f"{head}:tests/test_\udcff.py", f"{head}^{{tree}}"])
        assert tree.rev(top, f"{head}^{{tree}}") == head
        assert tree.rev(top, f"{head}:tests/test_\udcff.py") is None


def test_the_held_files_of_a_large_baseline_run_at_most_two_git_processes(tmp_path, monkeypatch):
    # covdiff classifies each test file of the baseline (in-source or not): the cost must not grow per file.
    from jacked.testdiet import covdiff
    from jacked.testdiet.baseline import Baseline

    hermetic_git(tmp_path, monkeypatch)
    top = make_repo(tmp_path / "repo")
    (top / "pytest.ini").write_text("[pytest]\n", encoding="ascii")
    cases = []
    for n in range(60):
        path = top / f"tests/f{n % 6}/test_{n}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_x():\n    assert True\n", encoding="ascii")
        cases.append((f"tests/f{n % 6}/test_{n}.py::test_x", "passed", f"tests/f{n % 6}/test_{n}.py"))
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "sixty test files")
    tree_hash = git(top, "rev-parse", "HEAD^{tree}")
    base = Baseline(run_id="20261128T090000000000Z-0a0b0c0d", runner="pytest", folder=".", commit="c", cases=tuple(cases))
    seen = _git_processes(monkeypatch)
    tests, in_source = covdiff.held_files(top, tree_hash, base)
    assert len(tests) == 60 and in_source == frozenset()
    assert len(seen) <= 2, "; ".join(_names(seen))
