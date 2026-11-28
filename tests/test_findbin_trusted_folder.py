"""``findbin.trusted_folder_refusal`` and the trust walk of a folder.

Moved from test_findbin.py.
"""

import os
import sys


from tests.test_findbin import (
    _executable,
    posix_only,
    win_repo,  # noqa: F401 - fixture
)


# ---------------------------------------------------------------------------
# PR2-A: every PATH hit, the candidate list of find_bin, the checked real path
# ---------------------------------------------------------------------------

@posix_only
def test_path_hits_gives_every_executable_hit_in_path_order_once(tmp_path, monkeypatch):
    import jacked.findbin as fb

    first, second, plain = (_executable(tmp_path / d / "tool") for d in ("a", "b", "c"))
    plain.chmod(0o644)  # not executable: shutil.which skips it
    entries = [str(first.parent), str(plain.parent), str(second.parent), str(first.parent)]
    monkeypatch.setenv("PATH", os.pathsep.join(entries))

    assert fb.path_hits("tool") == [str(first), str(second)]
    assert fb.path_hits("../tool") == []


def test_fallback_candidates_are_the_files_of_find_bin_in_its_order(tmp_path, monkeypatch):
    import jacked.findbin as fb

    name = "tool.exe" if sys.platform == "win32" else "tool"
    cargo = _executable(tmp_path / ".cargo" / "bin" / name)
    local = _executable(tmp_path / ".local" / "bin" / name)
    monkeypatch.delenv("UV_TOOL_BIN_DIR", raising=False)
    monkeypatch.delenv("XDG_BIN_HOME", raising=False)

    assert fb.fallback_candidates("tool", home=str(tmp_path)) == [str(local), str(cargo)]
    assert fb.fallback_candidates("a/tool", home=str(tmp_path)) == []


@posix_only
def test_trusted_real_path_gives_the_file_that_it_checked(tmp_path):
    import jacked.findbin as fb

    real = _executable(tmp_path.resolve() / "pkg" / "tool")
    link = tmp_path.resolve() / "bin" / "tool"
    link.parent.mkdir()
    link.symlink_to("../pkg/tool")

    assert fb.trusted_real_path(str(link)) == (str(real), None)
    link.parent.chmod(0o777)
    try:
        assert fb.trusted_real_path(str(link)) == (None, "a directory is world-writable")
        assert fb.trusted_path_refusal(str(link)) == "a directory is world-writable"
    finally:
        link.parent.chmod(0o755)


def test_windows_path_hits_keep_a_cwd_that_is_on_path_and_never_search_another_cwd(win_repo, monkeypatch):  # noqa: F811
    """PR2-A rule 4 keeps the cwd rule of find_on_path: the cwd is searched only when PATH lists it."""
    import jacked.findbin as fb

    repo, bindir = win_repo
    assert fb.path_hits("git") == [str(bindir / "git.exe")]

    monkeypatch.setenv("PATH", os.pathsep.join([str(repo), str(bindir)]))
    assert fb.path_hits("git") == [str(repo / "git.cmd"), str(bindir / "git.exe")]


@posix_only
def test_trusted_folder_refusal_walks_a_folder_as_trusted_real_path_walks_a_file(tmp_path):
    import jacked.findbin as fb

    folder = tmp_path.resolve() / "store" / "bin"
    tool = _executable(folder / "tool")

    assert fb.trusted_folder_refusal(str(folder)) is None
    assert fb.trusted_folder_refusal(str(tool)) == "a path component is not a directory"
    folder.parent.chmod(0o777)
    try:
        assert fb.trusted_folder_refusal(str(folder)) == "a directory is world-writable"
    finally:
        folder.parent.chmod(0o755)


@posix_only
def test_a_shared_sticky_folder_is_not_a_trusted_final_folder():
    """Review L3 of PR-2: anyone may add an entry to /tmp (root, mode 1777),
    so a caller that puts the folder on a PATH must not trust it. A folder
    of the user inside it stays trusted: the sticky bit pins it."""
    import stat

    import jacked.findbin as fb

    status = os.stat("/tmp")
    if status.st_uid != 0 or not status.st_mode & stat.S_ISVTX or not status.st_mode & 0o002:
        import pytest

        pytest.skip("/tmp on this machine is not a root-owned shared sticky folder")
    assert fb.trusted_folder_refusal("/tmp") == "candidate is a shared sticky directory"
    assert fb.trusted_real_path("/tmp") == (None, "candidate is a shared sticky directory")
