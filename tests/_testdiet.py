"""Shared helpers for the tests of jacked.testdiet.

Import them as ``from tests._testdiet import ...``. Each test module that
needs a repository defines its own fixture from ``make_repo``.

A repository shape (``repo_shape``) is built one time in each test session,
and each test gets its own copy of it. So a test never builds the same shape
again.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "testdiet"
REPORTS = FIXTURES / "reports"
PROJECTS = FIXTURES / "projects"
REPORT_ROOT = "/work"


def on_ci() -> bool:
    """True when the CI variable is true, 1 or yes (any case). "false", "0", empty and no variable are not CI."""
    return os.environ.get("CI", "").strip().lower() in ("true", "1", "yes")


def skip_or_fail_in_ci(reason: str) -> NoReturn:
    """Skip the test with ``reason``. On CI, fail it with one line instead.

    For a test that is the only proof of a behavior: CI runs pytest with no
    ``-rs``, so a skip there drops the proof with no sign. GitHub Actions
    sets CI=true.
    """
    if on_ci():
        pytest.fail(f"{reason}; on CI this test must run, so it fails instead of a skip", pytrace=False)
    pytest.skip(reason)



def fixture_reports(runner: str) -> list[Path]:
    """Return the JUnit files of the sample capture ``runner``."""
    path = REPORTS / f"{runner}.xml"
    if not path.is_file():
        raise FileNotFoundError(f"no sample report {path.name}; run tests/fixtures/testdiet/capture.py")
    return [path]


def fixture_project(runner: str) -> Path:
    """Return the folder of the sample project that the capture ``runner`` ran.

    In the sample reports, ``/work`` is this folder.
    """
    return PROJECTS / runner


def fixture_listing(runner: str) -> str:
    """Return the text of the test listing of the sample capture ``runner``."""
    return (REPORTS / f"{runner}.list.txt").read_bytes().decode("utf-8")


def provenance() -> dict:
    """Return the content of PROVENANCE.json."""
    return json.loads((FIXTURES / "PROVENANCE.json").read_bytes())


def private_hits(text: str, machine, *, allowed: frozenset[str] = frozenset()) -> list[str]:
    """Return each private value of ``machine`` that ``text`` holds: ``jacked.testdiet.privacy.private_hits``."""
    from jacked.testdiet import privacy

    return privacy.private_hits(text, machine, allowed=allowed)


#: The git variables that point git at another repository, index, object store or config.
_GIT_STATE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
              "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_CONFIG_PARAMETERS",
              "GIT_CONFIG_COUNT")


def hermetic_git(tmp_path: Path, monkeypatch) -> Path:
    """Make git hermetic for one test, and return ``tmp_path``.

    No system config, an empty global config, a ceiling at ``tmp_path``, no
    variable that points git at another repository or config (a hook can
    set them), and a fixed author.
    """
    global_config = tmp_path / "gitconfig-global"
    global_config.write_bytes(b"")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    for key in _GIT_STATE:
        monkeypatch.delenv(key, raising=False)
    for key, val in {
        "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.com",
    }.items():
        monkeypatch.setenv(key, val)
    return tmp_path


def git(repo: Path, *args: str) -> str:
    """Run git in ``repo``, assert exit 0, and return the output with no newline at the end.

    The leading space stays: in ``status --porcelain``, " M" (a work tree
    change) and "M " (a change in the index) differ only there.
    """
    proc = subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, f"git {args[0]} failed: {proc.stderr}"
    return proc.stdout.rstrip("\n")


def tree_of(cwd: Path, **kwargs):
    """The tree identity of ``cwd`` (``tree.tree_state(...)[0]``), or None."""
    from jacked.testdiet import tree

    return tree.tree_state(cwd, **kwargs)[0]


#: The folder of the shapes of this test session. The session fixture ``_testdiet_shape_root`` of
#: tests/unit/conftest.py sets it: under xdist, a folder that every worker of the session shares.
SHAPE_ROOT: Path | None = None
#: name: (the folder of the shape, the value of its builder), for each shape that this process has read.
_SHAPES: dict[str, tuple[Path, Any]] = {}
#: The longest wait, in seconds, for a shape that another worker builds.
_WAIT = 120.0


def repo_shape(name: str, build: Callable[[Path], Any]) -> tuple[Path, Any]:
    """The folder of the shape ``name`` and the value of its builder (as JSON gives it back).

    ``build(folder)`` fills ``folder`` and returns a value that JSON can
    hold. It runs one time in each test session: the first worker takes a
    lock and builds, and the other workers wait for the folder. The finished
    shape appears in one rename, so a reader never sees half of it. A build
    that fails removes the lock, so the next call builds again. Copy the
    shape with ``copy_shape``; never change it.
    """
    found = _SHAPES.get(name)
    if found is None:
        found = _SHAPES[name] = _shared_shape(name, build)
    return found


def _shared_shape(name: str, build: Callable[[Path], Any]) -> tuple[Path, Any]:
    root = SHAPE_ROOT
    if root is None:  # a process with no session fixture: a folder of its own
        root = Path(tempfile.mkdtemp(prefix="testdiet-shapes-"))
        atexit.register(shutil.rmtree, root, ignore_errors=True)
    done, lock = root / name, root / f"{name}.lock"
    deadline = time.monotonic() + _WAIT
    while not done.is_dir():
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            if time.monotonic() > deadline:
                raise TimeoutError(f"no shape {name} after {_WAIT:.0f} s: remove {lock} if no worker builds it")
            time.sleep(0.02)
            continue
        try:
            if not done.is_dir():
                work = root / f".{name}-{os.getpid()}"
                shutil.rmtree(work, ignore_errors=True)
                value = build(work / "shape")
                (work / "value.json").write_text(json.dumps(value), encoding="utf-8")
                os.rename(work, done)
        finally:
            lock.unlink(missing_ok=True)
    return done / "shape", json.loads((done / "value.json").read_text(encoding="utf-8"))


def copy_shape(folder: Path, dest: Path) -> Path:
    """Copy the shape ``folder`` to ``dest`` (a git repository with its store), and return ``dest``.

    git hashes the files of a copy again when it compares them with the
    index, because their inodes are new; the content and the times stay.
    """
    shutil.copytree(folder, dest, symlinks=True, dirs_exist_ok=True)
    return dest


_LAYOUT_SEEN: list[bool] = []


def shape_top(folder: Path, dest: Path) -> Path:
    """Copy the shape ``folder`` to ``dest`` and return the top of its work tree, with no git process.

    The top is the real path of ``dest``: a shape is a plain repository with its ``.git`` folder. The first call
    in a worker asks git for the top and the history store one time and checks that they agree with
    ``shape_top`` and ``shape_store``, so a change of the layout fails at once.
    """
    top = Path(os.path.realpath(copy_shape(folder, dest)))
    if not _LAYOUT_SEEN:
        from jacked.testdiet import tree

        assert tree.work_tree_top(top) == top, (tree.work_tree_top(top), top)
        assert tree.store_dir(top) == shape_store(top), (tree.store_dir(top), shape_store(top))
        _LAYOUT_SEEN.append(True)
    return top


def shape_store(top: Path) -> Path:
    """The history store of the copy of a shape at ``top`` (``tree.store_dir`` gives the same path)."""
    return top / ".git" / "jacked-tests"


def make_repo(path: Path) -> Path:
    """Make a git repository at ``path`` with one commit, and return ``path``.

    The git config is hermetic, as in tests/unit/test_git_reality.py: no
    system file, an empty global file and a fixed author. Call it inside a
    test that set ``GIT_CONFIG_NOSYSTEM``, ``GIT_CONFIG_GLOBAL`` and the
    author variables, or give those values here through the environment of
    the test. Each session builds the repository one time (``repo_shape``),
    and each call gets a copy of it.
    """
    folder, _ = repo_shape("repo", _build_repo)
    return copy_shape(folder, path)


def _build_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)

    def git(*args: str) -> None:
        proc = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)
        assert proc.returncode == 0, f"git {args[0]} failed: {proc.stderr}"

    git("init", "-q", "-b", "main")
    (path / "README.md").write_bytes(b"sample\n")
    git("add", "README.md")
    git("-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", "first")


#: The machine identities of ``fill_store``. Fixed values, so a test can
#: prove that no view prints them.
LOCAL_ID = "1f" * 16
LOCAL_TWIN_ID = "2e" * 16
TREE_1 = "a1" * 20
TREE_2 = "b2" * 20
COMMIT_1 = "c1" * 20
COMMIT_2 = "c2" * 20
COMMAND = "d4" * 32
#: The failing set that ``fill_store`` puts in three runs.
FAILING_ID = "tests/test_calc.py::test_fails"


def make_case(test_id: str, file: str | None, seconds: float | None, state: str = "passed",
          failure_type: str | None = None):
    from jacked.testdiet.model import CaseResult

    return CaseResult(id=test_id, file=file, seconds=seconds, state=state,
                      failure_type=failure_type, attempts=1)


#: The default of ``store_run(tree_changed=..., schema=...)``: the value of a normal run (see store_run).
_DEFAULT = object()


def store_run(store: Path, when: str, *, exit_code: int | None, tests=None, kind: str | None = "full",
              machine: str = "local", machine_id: str | None = LOCAL_ID, tree: str | None = TREE_1,
              commit: str = COMMIT_1, command_sha: str | None = COMMAND, source: str = "run",
              wall: float | None = 100.0, on_default_branch: bool | None = None,
              folder: str | None = ".", tree_changed=_DEFAULT, inputs_sha: str | None = None,
              schema: int | None | object = _DEFAULT, clean: bool = True,
              interrupted: bool | None = None, inputs_changed: bool | None = None, runner: str = "pytest") -> str:
    """Write one run into ``store`` and return its run ID.

    ``when`` is the UTC time of the run ID, as ``YYYYMMDDTHHMMSS``. ``tests``
    is a list of CaseResult, or None for a run with no report. With no
    ``tree_changed``, a run with a tree has False and a run with no tree has
    None. With no ``schema``, the run has the current ``SCHEMA``.
    """
    from datetime import datetime, timezone

    from jacked.testdiet import history
    from jacked.testdiet.model import SCHEMA, RunData, RunMeta, TreeId

    moment = datetime.strptime(when, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    data = None if tests is None else RunData(runner=runner, tests=tuple(tests), seconds_reported=None)
    cases = () if data is None else data.tests
    meta = RunMeta(
        id=history.new_run_id(moment), started=moment.isoformat(timespec="seconds"), source=source,
        wall_seconds=wall, exit_code=exit_code, verdict=history.verdict_of(exit_code, data),
        kind=kind, label=None, runner=None if data is None else runner, command_sha=command_sha,
        inputs_sha=inputs_sha, machine=machine, machine_id=machine_id,
        tree=None if tree is None else TreeId(commit=commit, tree=tree, clean=clean),
        tree_changed=((None if tree is None else False) if tree_changed is _DEFAULT
                      else tree_changed),
        on_default_branch=on_default_branch,
        counts=history.counts_of(data),
        seconds_reported=None, load_start=None, load_end=None, child_cpu_seconds=None,
        failing=history.failing_of(data), flaky=history.flaky_of(data),
        failing_sig=history.failing_signature(cases), folder=folder,
        schema=SCHEMA if schema is _DEFAULT else schema,
        test_seconds=history.sum_test_seconds(data), interrupted=interrupted, inputs_changed=inputs_changed,
    )
    history.write_run(store, meta, data)
    return meta.id


def fill_store(path: Path) -> Path:
    """Fill a history store at ``path`` and return ``path``.

    Two machines: ``local`` (identity ``LOCAL_ID``) and ``ci`` (records with
    no identity). Two trees. Green and red verdicts. The failing set of
    ``FAILING_ID`` is in three runs of ``local``. The newest full run is a
    green run of ``local`` on ``TREE_1`` whose files hold 10, 5, 3, 1 and 1
    seconds, and one test with no seconds.
    """
    green = [make_case("tests/test_calc.py::test_adds", "tests/test_calc.py", 1.0)]
    red = green + [make_case(FAILING_ID, "tests/test_calc.py", 0.5, "failed", "AssertionError")]
    newest = [
        make_case("tests/test_a.py::test_one", "tests/test_a.py", 6.0),
        make_case("tests/test_a.py::test_two", "tests/test_a.py", 4.0),
        make_case("tests/test_b.py::test_one", "tests/test_b.py", 5.0),
        make_case("tests/test_c.py::test_one", "tests/test_c.py", 3.0),
        make_case("tests/test_d.py::test_one", "tests/test_d.py", 1.0),
        make_case("tests/test_e.py::test_one", "tests/test_e.py", 1.0),
        make_case("tests/test_f.py::test_no_time", "tests/test_f.py", None),
    ]
    flaky = green + [make_case("tests/test_calc.py::test_flaky", "tests/test_calc.py", 0.2, "flaky")]
    store_run(path, "20261120T080000", exit_code=0, tests=green, wall=100.0, on_default_branch=True)
    store_run(path, "20261121T080000", exit_code=0, tests=flaky, wall=120.0, on_default_branch=True)
    store_run(path, "20261122T080000", exit_code=1, tests=red, tree=TREE_2, commit=COMMIT_2)
    store_run(path, "20261122T090000", exit_code=1, tests=red, tree=TREE_2, commit=COMMIT_2,
              kind="targeted")
    store_run(path, "20261123T080000", exit_code=1, tests=red, tree=TREE_2, commit=COMMIT_2)
    # The ci machine: records of a different machine, with no identity.
    ci = dict(machine="ci", machine_id=None, source="record", command_sha=None, wall=40.0)
    store_run(path, "20261124T080000", exit_code=0, tests=[make_case("ci::test_slow", "tests/test_ci.py", 30.0),
                                                           make_case("ci::test_fast", "tests/test_ci.py", 2.0)],
              **ci)
    store_run(path, "20261124T090000", exit_code=None, tests=green, **ci)
    store_run(path, "20261124T100000", exit_code=0, tests=None, **ci)
    store_run(path, "20261124T110000", exit_code=0, tests=red, **ci)
    store_run(path, "20261125T080000", exit_code=0, tests=newest, wall=90.0, on_default_branch=True)
    return path
