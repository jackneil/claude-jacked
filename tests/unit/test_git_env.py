"""Each git call that names its repository with ``-C <path>`` ignores the
repository variables of the environment (``jacked.git_env``).

git exports GIT_DIR and other variables to a hook, so that the git commands
of the hook find the repository of the hook (githooks(5)). jacked runs git
from hooks, and an inherited variable beats the repository that ``-C``
finds. This file has three parts:

- the helper: what ``clean_git_env`` removes and what it keeps;
- each reader that targets a repository: with the variables of a decoy
  repository in the environment, it reads the real repository;
- a guard that parses the package. A function that builds a ``git -C``
  argv must build its environment with ``clean_git_env``, give the argv to
  a call that has ``env=``, and never name ``os.environ``. A line can opt
  out with ``# git-env: allow <reason>``; the reason is required.

The modules under test are imported inside the tests, so that each part
fails on its own when the helper is missing.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

PKG = Path(__file__).resolve().parents[2] / "jacked"

_NINE = {
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
    "GIT_PREFIX", "GIT_QUARANTINE_PATH",
}


# --------------------------------------------------------------------------- #
# The helper
# --------------------------------------------------------------------------- #

def test_the_list_names_the_variables_that_select_a_repository():
    from jacked import git_env

    assert set(git_env.REPO_ENV_VARS) == _NINE
    assert len(git_env.REPO_ENV_VARS) == len(_NINE)


def test_the_clean_environment_drops_each_repository_variable_and_keeps_the_rest(monkeypatch):
    from jacked import git_env

    for key in _NINE:
        monkeypatch.setenv(key, "/somewhere/else")
    kept = {
        "GIT_AUTHOR_NAME": "a", "GIT_COMMITTER_EMAIL": "c@example.com",
        "GIT_CONFIG_GLOBAL": "/cfg", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.x", "GIT_CONFIG_VALUE_0": "y",
        "GIT_CONFIG_PARAMETERS": "'core.y'='z'", "GIT_OPTIONAL_LOCKS": "0",
        "GIT_CEILING_DIRECTORIES": "/ceiling", "JACKED_PROBE_VAR": "kept",
    }
    for key, value in kept.items():
        monkeypatch.setenv(key, value)

    env = git_env.clean_git_env()

    assert not _NINE & set(env)
    assert {key: env[key] for key in kept} == kept
    assert env["PATH"] == os.environ["PATH"]
    assert os.environ["GIT_DIR"] == "/somewhere/else"  # the process environment stays as it was


def test_the_clean_environment_of_a_given_base_is_a_copy():
    from jacked import git_env

    base = {"GIT_DIR": "/x/.git", "GIT_WORK_TREE": "/x", "PATH": "/bin"}
    assert git_env.clean_git_env(base) == {"PATH": "/bin"}
    assert base["GIT_DIR"] == "/x/.git"


def test_the_guarded_read_environment_has_no_repository_variable(monkeypatch, tmp_path):
    """The qa hook and git reality build their read environment here; the qa
    hook runs git with ``cwd=`` and no ``-C``, so this is its only guard."""
    from jacked import git_guard

    for key in _NINE:
        monkeypatch.setenv(key, str(tmp_path / "elsewhere"))
    monkeypatch.setattr(git_guard, "run_git", lambda argv, **kwargs: 1)
    env = git_guard.guarded_git_env("git", str(tmp_path))
    assert env is not None
    assert not _NINE & set(env)
    assert env["GIT_OPTIONAL_LOCKS"] == "0"


# --------------------------------------------------------------------------- #
# The readers: a decoy repository in the environment does not change the answer
# --------------------------------------------------------------------------- #

def _probe_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _NINE}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          env=_probe_env(), check=True).stdout.strip()


def _repo(path: Path, name: str) -> Path:
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "checkout", "-q", "-b", f"{name}-branch")
    _git(path, "remote", "add", "origin", f"https://example.invalid/{name}.git")
    (path / f"changed-{name}.txt").write_text("one\n", encoding="utf-8")
    _git(path, "add", f"changed-{name}.txt")
    _git(path, "commit", "-q", "-m", f"{name}: first")
    (path / f"changed-{name}.txt").write_text("two\n", encoding="utf-8")
    return path


@pytest.fixture
def repos(tmp_path, monkeypatch):
    for key in _NINE:
        monkeypatch.delenv(key, raising=False)
    config = tmp_path / "gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    for key in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{key}_NAME", "test")
        monkeypatch.setenv(f"{key}_EMAIL", "test@example.com")
    real = _repo(tmp_path / "real", "real")
    decoy = _repo(tmp_path / "decoy", "decoy")
    return SimpleNamespace(real=real, decoy=decoy, head=_git(real, "rev-parse", "HEAD"))


def _capture_branch(repos):
    from jacked.memory import capture

    return capture.current_branch(str(repos.real)), "real-branch"


def _merge_git_head(repos):
    from jacked.memory import merge_git

    return (merge_git.git(repos.real, ["rev-parse", "HEAD"]) or "").strip(), repos.head


def _vault_remote(repos):
    from jacked.memory import vault

    return vault._git_remote_url(repos.real), "https://example.invalid/real.git"


def _issue_queue_origin(repos):
    from jacked.service import issue_queue_refresh

    return issue_queue_refresh._origin_url("git", str(repos.real)), "https://example.invalid/real.git"


def _testdiet_head(repos):
    from jacked.testdiet import gitproc

    code, out = gitproc.git(repos.real, "rev-parse", "HEAD")
    return (code, out.decode().strip()), (0, repos.head)


def _git_reality_branch(repos):
    from jacked.data.hooks import git_reality

    return (git_reality._git("git", str(repos.real), "branch", "--show-current") or "").strip(), "real-branch"


def _qa_changed_files(repos):
    from jacked.data.hooks import qa_suggest

    return qa_suggest._get_changed_files(str(repos.real)), ["changed-real.txt"]


_READERS = {
    "capture.current_branch": _capture_branch,
    "merge_git.git": _merge_git_head,
    "vault._git_remote_url": _vault_remote,
    "issue_queue_refresh._origin_url": _issue_queue_origin,
    "testdiet.gitproc.git": _testdiet_head,
    "git_reality._git": _git_reality_branch,
    "qa_suggest._get_changed_files": _qa_changed_files,
}


@pytest.mark.parametrize("reader", sorted(_READERS))
def test_a_reader_reads_its_own_repository_when_the_environment_names_another(repos, reader):
    with pytest.MonkeyPatch.context() as m:
        m.setenv("GIT_DIR", str(repos.decoy / ".git"))
        m.setenv("GIT_WORK_TREE", str(repos.decoy))
        m.setenv("GIT_INDEX_FILE", str(repos.decoy / ".git" / "index"))
        got, expected = _READERS[reader](repos)
    assert got == expected


# --------------------------------------------------------------------------- #
# The guard: every git -C argv in the package gets the clean environment
# --------------------------------------------------------------------------- #

_ALLOW_RE = re.compile(r"#\s*git-env:\s*allow\s+\S")
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _own_nodes(func: ast.AST):
    """The nodes of ``func``, without the nodes of a function or class defined in it."""
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (*_FUNCS, ast.ClassDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))


def _is_git_c_argv(node: ast.AST) -> bool:
    """``[<git program>, "-C", ...]``: a list or tuple whose second item is "-C"."""
    if not isinstance(node, (ast.List, ast.Tuple)) or len(node.elts) < 2:
        return False
    second, first = node.elts[1], node.elts[0]
    if not (isinstance(second, ast.Constant) and second.value == "-C"):
        return False
    # A literal program name other than git (tar -C, make -C) is not a git call.
    return not (isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value != "git")


def _names_call(node: ast.AST, name: str) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == name) or (
        isinstance(func, ast.Attribute) and func.attr == name)


def _is_os_environ(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "environ" and (
        isinstance(node.value, ast.Name) and node.value.id == "os")


def _argv_reaches_env_call(nodes: list[ast.AST], argv: ast.AST) -> bool:
    """True when ``argv`` (or a name bound to it) is an argument of a call that has ``env=``."""
    names = {target.id for node in nodes if isinstance(node, ast.Assign) and node.value is argv
             for target in node.targets if isinstance(target, ast.Name)}
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        carries = any(arg is argv or (isinstance(arg, ast.Name) and arg.id in names) for arg in node.args)
        if carries and any(kw.arg == "env" for kw in node.keywords):
            return True
    return False


def problems(source: str, label: str) -> tuple[set[str], list[str]]:
    """The ``git -C`` sites of ``source`` (as ``label::function``) and the rule each one breaks."""
    tree = ast.parse(source)
    lines = source.splitlines()
    sites: set[str] = set()
    found: list[str] = []
    for func in (n for n in ast.walk(tree) if isinstance(n, _FUNCS)):
        nodes = list(_own_nodes(func))
        argvs = [n for n in nodes if _is_git_c_argv(n)]
        if not argvs:
            continue
        site = f"{label}::{func.name}"
        sites.add(site)
        if all(_ALLOW_RE.search(lines[a.lineno - 1]) for a in argvs):
            continue
        if not any(_names_call(n, "clean_git_env") for n in nodes):
            found.append(f"{site}: builds a git -C argv but never calls clean_git_env()")
        if any(_is_os_environ(n) for n in nodes):
            found.append(f"{site}: names os.environ; start from clean_git_env() instead")
        for argv in argvs:
            if not _argv_reaches_env_call(nodes, argv):
                found.append(f"{site}: the git -C argv at line {argv.lineno} reaches no call with env=")
    return sites, found


# The git -C sites of the package today: the scan must still see each one,
# so a change that breaks the scan cannot make it pass by finding nothing.
_KNOWN_SITES = {
    "jacked/data/hooks/git_reality.py::_run",
    "jacked/git_guard.py::guarded_git_env",
    "jacked/memory/capture.py::current_branch",
    "jacked/memory/merge_git.py::git",
    "jacked/memory/vault.py::_git_remote_url",
    "jacked/memory/vault.py::_run_git",
    "jacked/service/issue_queue_refresh.py::_origin_url",
    "jacked/testdiet/gitproc.py::git_buffer",
}


def test_every_git_dash_c_call_in_the_package_gets_the_clean_environment():
    sites: set[str] = set()
    found: list[str] = []
    for path in sorted(PKG.rglob("*.py")):
        label = path.relative_to(PKG.parent).as_posix()
        file_sites, file_problems = problems(path.read_text(encoding="utf-8"), label)
        sites |= file_sites
        found += file_problems
    assert _KNOWN_SITES <= sites, f"the scan no longer sees: {sorted(_KNOWN_SITES - sites)}"
    assert found == [], "\n".join(found)


def test_the_guard_flags_an_inherited_environment():
    bad = (
        "import os, subprocess\n"
        "def read(git, path):\n"
        "    return subprocess.run([git, '-C', path, 'status'], env=os.environ)\n"
        "def bare(git, path):\n"
        "    return subprocess.run([git, '-C', path, 'status'])\n"
        "def bound(git, path):\n"
        "    env = clean_git_env()\n"
        "    argv = [git, '-C', path, 'status']\n"
        "    return run_git(argv, env=env)\n"
        "def other(path):\n"
        "    return subprocess.run(['tar', '-C', path, '-xf', 'a.tar'])\n"
        "def allowed(git, path):\n"
        "    return subprocess.run([git, '-C', path, 'status'])  # git-env: allow a test of the opt-out\n"
    )
    sites, found = problems(bad, "x.py")
    assert sites == {"x.py::read", "x.py::bare", "x.py::bound", "x.py::allowed"}
    assert sorted(found) == [
        "x.py::bare: builds a git -C argv but never calls clean_git_env()",
        "x.py::bare: the git -C argv at line 5 reaches no call with env=",
        "x.py::read: builds a git -C argv but never calls clean_git_env()",
        "x.py::read: names os.environ; start from clean_git_env() instead",
    ]
