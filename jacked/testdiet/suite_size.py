"""Whether a test run, as typed, runs most of its repository's suite.

The ``suite_governor`` hook asks this before a subagent's test command runs,
so it has only the command and the folder it runs in. Naming the suite is not
enough: ``pytest tests/unit`` can be nine tenths of a suite, and ``bun test``
with every library listed is all of it. So a run counts as full when its
scope holds at least half of the test files of its repository, counted on
disk for the runner's own language (``testfiles``). The scope is the folders
it names, or, with no target, the folder it starts in: a bare ``pytest`` in a
sub-package runs that sub-package. A list of files only is a deliberate
choice and never counts. A tiny suite (under ``MIN_FILES`` test files) is
cheap and never counts.

The hook runs before Claude Code's permission check, so this module never
reads a path on another machine (a UNC share): such a run is judged not
whole. A walk that passes ``WALK_DIRS`` folders or ``WALK_SECONDS`` gives up,
and the run is judged not whole, so a huge tree never stalls a tool call.

Replayed over three months of subagent runs on one machine, the folder-name
rule caught 76 of 312 full runs; this rule replaced it. Standard library only:
the hook loads this module on each test command of a subagent.
"""

from __future__ import annotations

import os
import re
import sys
import time
from functools import lru_cache
from pathlib import Path

from jacked.testdiet.testfiles import file_language, language_of

#: A suite with fewer test files is cheap, and a run of all of it is not refused.
MIN_FILES = 10
#: A walk gives up past this many folders, or this many seconds: the run is then judged not whole.
WALK_DIRS = 20_000
WALK_SECONDS = 3.0
_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".tox",
                        ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "site-packages", ".next", "coverage",
                        "target", ".turbo", ".cache"})
#: pytest options whose value is the next argument, so it is not a target.
_PYTEST_OPTS_WITH_VALUE = frozenset({
    "-n", "-k", "-m", "-p", "-c", "-o", "-W", "--dist", "--maxfail", "--deselect", "--ignore", "--ignore-glob",
    "--rootdir", "--basetemp", "--junitxml", "--junit-xml", "--confcutdir", "--timeout", "--durations",
    "--tb", "--maxprocesses", "--import-mode", "--log-level", "--cov", "--cov-report", "--testmon-env",
})
#: Options that select a part of the suite: with a value, and alone.
_FILTERS_WITH_VALUE = frozenset({"-k", "-m", "--deselect", "-t", "--testNamePattern", "--test-name-pattern",
                                 "--grep", "-g"})
_FILTER_FLAGS = frozenset({"--lf", "--last-failed", "--sw", "--stepwise", "--changed", "--onlyChanged",
                           "--findRelatedTests"})
_JS_OPTS_WITH_VALUE = frozenset({"--cwd", "--preload", "--timeout", "--reporter", "--config", "-c", "--project",
                                 "--shard", "--maxWorkers", "--pool", "--environment", "--root", "-r", "--dir",
                                 "--rootDir", "--workspace", "--outputFile", "--testTimeout", "--bail"})
#: A shell redirection (``2>&1``, ``>``, ``2>/dev/null``): never a target. A bare one takes the next token.
_REDIRECT = re.compile(r"^\d*(?:>>?|<)(?:&\d+)?")
_SUITE_ROOT_NAMES = frozenset({"tests", "test", "spec", "specs", "__tests__"})
#: Options that make the runner list, describe or report, not run tests.
_NOT_A_RUN = frozenset({"--version", "-V", "--help", "-h", "--collect-only", "--co", "--fixtures", "--markers",
                        "--listTests", "--list", "-list"})
#: The options that move the folder a runner starts in (uv, bun, npm, vitest, jest).
_FOLDER_OPTION = re.compile(
    r"(?:^|\s)(?:--directory|--cwd|--prefix|--root|--rootDir|--dir)(?:=|\s+)(\"[^\"]+\"|'[^']+'|\S+)")
_CD = re.compile(r"^\s*(?:cd|Set-Location|pushd|sl)\s+(?:-Path\s+|-LiteralPath\s+)?(\"[^\"]+\"|'[^']+'|\S+)\s*$", re.I)
_MSYS = re.compile(r"^/([a-zA-Z])(?=/|$)")


class TooBig(Exception):
    """A folder that is too big or too slow to count: the run is judged not whole."""


def native(text: str) -> str:
    """A Git Bash path (``/c/x``) as Windows reads it (``C:/x``); on other systems, or for other text, as it is.

    >>> native("/c/Github/repo/tests") == ("C:/Github/repo/tests" if sys.platform == "win32" else "/c/Github/repo/tests")
    True
    >>> native("tests/unit")
    'tests/unit'
    """
    found = _MSYS.match(text) if sys.platform == "win32" else None
    return f"{found.group(1).upper()}:/{text[found.end():].lstrip('/')}" if found else text


def is_remote(text: str) -> bool:
    """True for a path on another machine (``\\\\host\\share``, ``//host/share``), which the hook never reads.

    Windows reads either slash as a separator, so ``/\\host`` is remote too.

    >>> is_remote("//host/share/tests"), is_remote("\\\\\\\\host\\\\share"), is_remote("tests"), is_remote("/r/x")
    (True, True, False, False)
    >>> is_remote("/\\\\host\\\\share"), is_remote("\\\\/host/share")
    (True, True)
    """
    return text.replace("\\", "/").startswith("//")


def repo_root(start: Path) -> Path | None:
    """The nearest folder at or above ``start`` that holds ``.git``, or None."""
    try:
        here = start.resolve()
    except OSError:
        return None
    for folder in (here, *here.parents):
        if (folder / ".git").exists():
            return folder
    return None


@lru_cache(maxsize=256)
def count_test_files(folder: Path, runner: str) -> int:
    """The test files of ``runner``'s language under ``folder``, skipping vendored and build folders.

    Raises ``TooBig`` past ``WALK_DIRS`` folders or ``WALK_SECONDS``.
    """
    language = language_of(runner)
    deadline = time.monotonic() + WALK_SECONDS
    count = seen = 0
    for here, dirs, files in os.walk(folder):
        seen += 1
        if seen > WALK_DIRS or time.monotonic() > deadline:
            raise TooBig(str(folder))
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        base = here.replace(os.sep, "/")
        count += sum(1 for name in files if file_language(f"{base}/{name}") == language)
    return count


def _unquote(text: str) -> str:
    return text.strip("\"'")


def _join(base: Path | None, text: str) -> Path:
    path = Path(native(_unquote(text)))
    return path if path.is_absolute() or base is None else base / path


def next_cwd(segment: str, cwd: Path | None) -> Path | None:
    """The folder after a ``cd``, ``Set-Location`` or ``pushd`` segment; ``cwd`` for any other segment.

    >>> next_cwd("cd sub", Path("/r")).as_posix()
    '/r/sub'
    >>> next_cwd("Set-Location C:/x", None).as_posix()
    'C:/x'
    >>> next_cwd("pytest", Path("/r")).as_posix()
    '/r'
    """
    found = _CD.match(segment)
    return _join(cwd, found.group(1)) if found else cwd


def run_folder(segment: str, cwd: Path | None) -> Path | None:
    """The folder a runner starts in: ``uv run --directory X``, ``bun test --cwd X``, ``vitest --root X``.

    >>> run_folder("uv run --directory apps/export pytest tests", Path("/r")).as_posix()
    '/r/apps/export'
    >>> run_folder("pytest tests --rootdir=x", Path("/r")).as_posix()
    '/r'
    """
    found = _FOLDER_OPTION.search(segment)
    return _join(cwd, found.group(1)) if found else cwd


def _targets(runner: str, args: list[str]) -> tuple[list[str], bool]:
    """The positional targets of a run, and whether an option selects a part of the suite.

    >>> _targets("pytest", ["-n", "auto", "-p", "no:cacheprovider", "tests"])
    (['tests'], False)
    >>> _targets("pytest", ["tests", "-k", "slot"])
    (['tests'], True)
    >>> _targets("vitest", ["run", "src/a.test.ts", "--root", "/r", "--reporter", "dot", "2>&1"])
    (['src/a.test.ts'], False)
    >>> _targets("pytest", ["tests", ">", "out.txt", "2>/dev/null"])
    (['tests'], False)
    """
    with_value = _PYTEST_OPTS_WITH_VALUE if runner == "pytest" else _JS_OPTS_WITH_VALUE
    targets: list[str] = []
    filtered = skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        redirect = _REDIRECT.match(arg)
        if redirect:
            skip = redirect.end() == len(arg) and "&" not in arg  # `> out.txt`: the file is not a target
            continue
        name = arg.split("=", 1)[0]
        filtered = filtered or name in _FILTERS_WITH_VALUE or name in _FILTER_FLAGS
        if arg.startswith("-"):
            skip = "=" not in arg and (arg in with_value or arg in _FILTERS_WITH_VALUE)
            continue
        if runner != "pytest" and arg in ("run", "watch", "--"):
            continue
        targets.append(_unquote(arg))
    return targets, filtered


def named_targets(runner: str, args: list[str]) -> list[str]:
    """The test paths a run names itself (``go test ./...`` names every package).

    >>> named_targets("pytest", ["-n", "auto", "-q"]), named_targets("go test", ["./..."])
    ([], ['./...'])
    """
    return _targets(runner, args)[0]


def _names_the_suite(target: str) -> bool:
    """With no folder to count in: True for the repository root or a top-level test folder, by name.

    >>> [_names_the_suite(t) for t in (".", "tests", "tests/unit", "tests/a_test.py")]
    [True, True, False, False]
    """
    if "::" in target or re.search(r"\.(py|[jt]sx?|mjs|cjs|go)$", target):
        return False
    parts = [p for p in target.replace("\\", "/").split("/") if p not in ("", ".")]
    return not parts or (len(parts) == 1 and parts[0].lower() in _SUITE_ROOT_NAMES)


def is_full_suite(runner: str, args: list[str], cwd: Path | None = None) -> bool:
    """True when the run, as typed, runs at least half of its repository's suite.

    ``cwd`` is the folder the runner starts in (see ``run_folder`` and
    ``next_cwd``). With no ``cwd``, only names are judged: no target, the
    repository root, or a top-level test folder.

    >>> is_full_suite("pytest", ["-q", "-n", "auto"])
    True
    >>> is_full_suite("pytest", ["tests/unit/test_a.py", "-q"])
    False
    >>> is_full_suite("pytest", ["tests", "-k", "slot"])
    False
    >>> is_full_suite("vitest", ["run"])
    True
    >>> is_full_suite("go test", ["./..."]), is_full_suite("go test", ["./pkg/a"])
    (True, False)
    >>> is_full_suite("pytest", ["--version"]) or is_full_suite("pytest", ["--collect-only", "-q"])
    False
    >>> is_full_suite("pytest", ["tests"], Path("//host/share/repo"))
    False
    """
    if _NOT_A_RUN.intersection(args):
        return False
    targets, filtered = _targets(runner, args)
    if filtered:
        return False
    if runner == "go test":
        if targets != ["./..."]:
            return False
        targets = []  # every package under the folder it starts in
    elif runner.startswith("cargo"):
        return not targets
    if cwd is None:
        return not targets or all(_names_the_suite(t) for t in targets)
    if is_remote(str(cwd)) or any(is_remote(native(t)) for t in targets):
        return False
    try:
        return _share_is_full(runner, targets, cwd)
    except TooBig:
        return False


def _share_is_full(runner: str, targets: list[str], cwd: Path) -> bool:
    scope = [_join(cwd, t.split("::", 1)[0]) for t in targets]
    if any(is_remote(str(path)) for path in scope):
        return False  # judged on the path the disk call would use: the hook runs before the permission check
    if scope and not any(path.is_dir() for path in scope):
        return False  # a list of files is a choice, never the lazy whole suite
    scope = scope or [cwd]
    root = repo_root(scope[0]) or repo_root(cwd)
    if root is None:
        return not targets or all(_names_the_suite(t) for t in targets)
    total = count_test_files(root, runner)
    if total < MIN_FILES:
        return False
    return sum(_files_in(path, runner) for path in scope) * 2 >= total


def _files_in(path: Path, runner: str) -> int:
    if path.is_dir():
        return count_test_files(path.resolve(), runner)
    return 1 if path.exists() else 0
