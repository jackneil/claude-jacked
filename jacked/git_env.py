"""The environment of a git call that names its repository with ``-C <path>``.

git exports the variables that select a repository to each hook
(githooks(5): "Environment variables, such as GIT_DIR, GIT_WORK_TREE, etc.,
are exported so that Git commands run by the hook can correctly locate the
repository"). A hook in a linked worktree always gets an absolute GIT_DIR.
Such a variable beats the repository that ``git -C <path>`` finds. jacked
runs git from hooks (the post-merge capture and the Claude Code hooks), so
each git call that names its repository with ``-C`` starts from
``clean_git_env``: a copy of the environment without these variables.
``tests/unit/test_git_env.py`` parses the package and fails on a ``git -C``
call that does not.

This module imports nothing from jacked. It is a module of its own, and not
a part of ``jacked.git_guard``, because an interpreter in the middle of an
upgrade can hold an older ``jacked.git_guard``: a new module that imports a
name from here reads this file from disk (see ``jacked.mixed_generation``).
"""
from __future__ import annotations

import os
from collections.abc import Mapping

#: The variables that select a repository, a work tree, an index, an object
#: store or a ref namespace. The config variables (``GIT_CONFIG_*``), the
#: identity variables (``GIT_AUTHOR_*``, ``GIT_COMMITTER_*``),
#: ``GIT_CEILING_DIRECTORIES`` and ``GIT_OPTIONAL_LOCKS`` stay.
REPO_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
    "GIT_QUARANTINE_PATH",
)

_DROP = frozenset(REPO_ENV_VARS)


def clean_git_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a copy of ``base_env`` (default ``os.environ``) without ``REPO_ENV_VARS``.

    The ``-C <path>`` of the call then selects the repository. A caller that
    must select an index or an object store for one call adds that variable
    to the result. On Windows a variable name has no case, so the names are
    compared in upper case there.

    >>> clean_git_env({"GIT_DIR": "/x/.git", "GIT_INDEX_FILE": "/x/index", "PATH": "/bin"})
    {'PATH': '/bin'}
    """
    env = os.environ if base_env is None else base_env
    fold = str.upper if os.name == "nt" else str
    return {key: value for key, value in env.items() if fold(key) not in _DROP}
