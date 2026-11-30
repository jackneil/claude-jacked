"""Vault git calls ignore the repository variables that a git hook exports.

git exports variables such as GIT_DIR to a hook, so that the git commands
of the hook find the repository of the hook (githooks(5)). A hook in a
linked worktree always gets an absolute GIT_DIR. jacked runs
``git -C <vault>`` from a hook (the post-merge capture), and an inherited
GIT_DIR, GIT_WORK_TREE or GIT_INDEX_FILE beats the repository that ``-C``
finds. These tests make a second repository ("other"), put its variables in
the environment around the call under test only, and prove that a vault
commit and the vault sync change the vault and nothing else.

Each probe of a repository state runs git with an environment that the test
builds itself, so a probe never follows the variables under test.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from jacked.memory import recall
from jacked.memory import vault as vault_mod

REPO_ROOT = Path(__file__).resolve().parents[2]

# The variables that name a repository, a work tree, an index or an object
# store. The test removes them from its own probes; the code under test must
# ignore them by itself.
_REPO_VARS = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
    "GIT_PREFIX", "GIT_QUARANTINE_PATH",
)

NOTE = "groups/g/decision/inherited-env.md"


def _probe_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _REPO_VARS}


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          env=_probe_env(), check=True)
    return proc.stdout.strip()


def _snapshot(repo: Path) -> dict:
    """The state that a stray git write changes: HEAD, every branch, the index, the status."""
    return {
        "head": _git(repo, "rev-parse", "HEAD"),
        "branches": _git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads"),
        "index": _git(repo, "ls-files", "--stage"),
        "status": _git(repo, "status", "--porcelain", "--untracked-files=all"),
    }


def _tree(repo: Path) -> list[str]:
    return sorted(_git(repo, "ls-tree", "-r", "--name-only", "HEAD").splitlines())


def _commit_file(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def world(tmp_path, monkeypatch):
    for key in _REPO_VARS:
        monkeypatch.delenv(key, raising=False)
    config = tmp_path / "gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    for key in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{key}_NAME", "test")
        monkeypatch.setenv(f"{key}_EMAIL", "test@example.com")
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("JACKED_HOME", str(home))
    vault = tmp_path / "vault"
    monkeypatch.setenv("JACKED_VAULT_DIR", str(vault))

    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    _git(other, "checkout", "-q", "-b", "main")
    _commit_file(other, "tracked.txt", "other content\n", "other: first")

    vault_mod.init_vault(vault, [], {})
    return SimpleNamespace(tmp=tmp_path, vault=vault, other=other)


def _linked_worktree(world) -> tuple[Path, str]:
    """A linked worktree of "other", and the git folder that git exports to its hooks."""
    wt = world.tmp / "other-wt"
    _git(world.other, "worktree", "add", "-q", "-b", "side", str(wt))
    return wt, _git(wt, "rev-parse", "--absolute-git-dir")


def _case_git_dir(world):
    return {"GIT_DIR": str(world.other / ".git")}, [world.other]


def _case_work_tree_and_index(world):
    return {
        "GIT_WORK_TREE": str(world.other),
        "GIT_INDEX_FILE": str(world.other / ".git" / "index"),
    }, [world.other]


def _case_linked_worktree(world):
    wt, git_dir = _linked_worktree(world)
    return {"GIT_DIR": git_dir}, [world.other, wt]


_CASES = {
    "git_dir": _case_git_dir,
    "work_tree_and_index": _case_work_tree_and_index,
    "linked_worktree": _case_linked_worktree,
}


def _write_note(vault: Path, rel: str = NOTE) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("one fact\n", encoding="utf-8")


# --------------------------------------------------------------------------- #
# The vault commit
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("case", sorted(_CASES))
def test_a_vault_commit_changes_only_the_vault_when_the_environment_names_another_repository(world, case):
    inherited, watched = _CASES[case](world)
    before = {repo: _snapshot(repo) for repo in watched}
    vault_files = _tree(world.vault)
    vault_head = _git(world.vault, "rev-parse", "HEAD")
    _write_note(world.vault)

    with pytest.MonkeyPatch.context() as m:
        for key, value in inherited.items():
            m.setenv(key, value)
        vault_mod.commit_all(world.vault, "memory: test commit")

    for repo in watched:
        assert _snapshot(repo) == before[repo], f"the commit changed {repo.name}"
    assert _tree(world.vault) == sorted([*vault_files, NOTE])
    assert _git(world.vault, "rev-parse", "HEAD~1") == vault_head
    assert _git(world.vault, "log", "-1", "--format=%s") == "memory: test commit"
    assert _git(world.vault, "status", "--porcelain") == ""


def test_a_vault_commit_with_no_inherited_variable_still_commits(world):
    vault_head = _git(world.vault, "rev-parse", "HEAD")
    _write_note(world.vault)
    vault_mod.commit_all(world.vault, "memory: plain commit")
    assert _git(world.vault, "rev-parse", "HEAD~1") == vault_head
    assert NOTE in _tree(world.vault)


def test_a_vault_reached_through_a_symlink_still_commits(world):
    link = world.tmp / "vault-link"
    try:
        link.symlink_to(world.vault, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system cannot make a directory symlink")
    _write_note(link)
    vault_mod.commit_all(link, "memory: commit through a link")
    assert NOTE in _tree(world.vault)


def test_a_post_merge_hook_in_a_linked_worktree_commits_into_the_vault_only(world):
    """The real path: git runs a post-merge hook in a linked worktree, and the
    hook runs a Python process that writes a note and commits the vault."""
    wt, _ = _linked_worktree(world)
    _git(world.other, "checkout", "-q", "-b", "topic")
    _commit_file(world.other, "topic.txt", "topic content\n", "topic: one")
    _git(world.other, "checkout", "-q", "main")

    errors = world.tmp / "hook.err"
    script = world.tmp / "hook_commit.py"
    script.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "from jacked.memory import vault\n"
        f"v = Path({str(world.vault)!r})\n"
        "note = v / 'groups' / 'g' / 'decision' / 'from-hook.md'\n"
        "note.parent.mkdir(parents=True, exist_ok=True)\n"
        "note.write_text('one fact\\n', encoding='utf-8')\n"
        "vault.commit_all(v, 'memory: capture merge from a hook')\n",
        encoding="utf-8",
    )
    hook = Path(_git(world.other, "rev-parse", "--path-format=absolute", "--git-path", "hooks")) / "post-merge"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        f'exec "{Path(sys.executable).as_posix()}" "{script.as_posix()}" 2> "{errors.as_posix()}"\n',
        encoding="utf-8",
    )
    hook.chmod(0o755)
    main_before = _git(world.other, "rev-parse", "main")

    _git(wt, "merge", "-q", "--no-ff", "-m", "merge topic", "topic")

    assert errors.read_text(encoding="utf-8") == ""
    assert _git(wt, "log", "-1", "--format=%s") == "merge topic"
    assert _git(wt, "status", "--porcelain") == ""
    assert _git(wt, "ls-files").splitlines() == ["topic.txt", "tracked.txt"]
    assert _git(world.other, "rev-parse", "main") == main_before
    assert _git(world.vault, "log", "-1", "--format=%s") == "memory: capture merge from a hook"
    assert "groups/g/decision/from-hook.md" in _tree(world.vault)


# --------------------------------------------------------------------------- #
# A vault folder that is not its own repository
# --------------------------------------------------------------------------- #

def _nested_vault(world) -> Path:
    """A vault folder inside "other" with no git folder of its own."""
    nested = world.other / "nested-vault"
    nested.mkdir()
    (nested / "vault.json").write_text("{}\n", encoding="utf-8")
    return nested


def test_a_vault_folder_without_its_own_repository_refuses_the_commit(world):
    nested = _nested_vault(world)
    before = _snapshot(world.other)
    with pytest.raises(RuntimeError, match="not the top folder of its own git repository"):
        vault_mod.commit_all(nested, "memory: test commit")
    assert _snapshot(world.other) == before
    assert _git(world.other, "diff", "--cached", "--name-only") == ""


def test_a_vault_folder_outside_any_repository_refuses_the_commit(world, tmp_path, monkeypatch):
    loose = tmp_path / "loose"
    loose.mkdir()
    (loose / "vault.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(RuntimeError, match="not the top folder of its own git repository"):
        vault_mod.commit_all(loose, "memory: test commit")
    assert not (loose / ".git").exists()


# --------------------------------------------------------------------------- #
# The vault sync (recall)
# --------------------------------------------------------------------------- #

def _origin_with_a_new_commit(world, repo: Path, name: str) -> str:
    """Give ``repo`` an ``origin`` (a local bare repository) one commit ahead. Return that commit."""
    bare = world.tmp / f"{name}.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True, capture_output=True,
                   env=_probe_env())
    branch = _git(repo, "branch", "--show-current")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "-u", "origin", branch)
    pusher = world.tmp / f"{name}-pusher"
    subprocess.run(["git", "clone", "-q", "-b", branch, str(bare), str(pusher)], check=True,
                   capture_output=True, env=_probe_env())
    _commit_file(pusher, f"{name}-upstream.txt", "upstream\n", f"{name}: upstream")
    _git(pusher, "push", "-q", "origin", branch)
    return _git(pusher, "rev-parse", "HEAD")


@pytest.mark.parametrize("vault_has_origin", [True, False])
def test_the_remote_check_reads_the_vault_remote(world, vault_has_origin):
    remote = world.vault if vault_has_origin else world.other
    _git(remote, "remote", "add", "origin", "https://example.invalid/remote.git")
    with pytest.MonkeyPatch.context() as m:
        m.setenv("GIT_DIR", str(world.other / ".git"))
        assert recall._has_remote(world.vault) is vault_has_origin


def test_the_dirty_check_reads_the_vault_work_tree(world):
    with pytest.MonkeyPatch.context() as m:
        m.setenv("GIT_DIR", str(world.other / ".git"))
        assert recall._is_dirty(world.vault) is False


def test_the_sync_pull_fast_forwards_the_vault_and_not_the_named_repository(world):
    vault_upstream = _origin_with_a_new_commit(world, world.vault, "vault-origin")
    _origin_with_a_new_commit(world, world.other, "other-origin")
    other_before = _snapshot(world.other)
    vault_files = _tree(world.vault)

    with pytest.MonkeyPatch.context() as m:
        m.setenv("GIT_DIR", str(world.other / ".git"))
        ok, err = recall._pull_ff_only(world.vault)

    assert (ok, err) == (True, None)
    assert _git(world.vault, "rev-parse", "HEAD") == vault_upstream
    assert _tree(world.vault) == sorted([*vault_files, "vault-origin-upstream.txt"])
    assert _snapshot(world.other) == other_before
    assert not (world.vault / "other-origin-upstream.txt").exists()


def test_the_sync_pull_refuses_a_vault_folder_without_its_own_repository(world):
    _origin_with_a_new_commit(world, world.other, "other-origin")
    nested = _nested_vault(world)
    before = _snapshot(world.other)
    ok, err = recall._pull_ff_only(nested)
    assert ok is False
    assert "not the top folder of its own git repository" in err
    assert _snapshot(world.other) == before
    assert not (world.other / "other-origin-upstream.txt").exists()
