"""Whether a test run, as typed, runs most of its repository's suite.

The ``suite_governor`` hook asks this before a subagent's test command runs,
so it has only the command and the folder it runs in. Naming the suite is not
enough: ``pytest tests/unit`` can be nine tenths of a suite, and ``bun test``
with every library listed is all of it. So a run counts as full when it names
no target (the runner's default is the whole suite), or when it names a
folder and its targets hold at least half of the test files of their
repository, counted on disk for the runner's own language. A list of files
only is a deliberate choice and never counts. A tiny suite (under
``MIN_FILES`` test files) is cheap and never counts.

Replayed over three months of subagent runs on one machine, the folder-name
rule caught 76 of 312 full runs; this rule replaced it. Standard library only:
the hook loads this module on each test command of a subagent.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

#: A suite with fewer test files is cheap, and a run of all of it is not refused.
MIN_FILES = 10
#: A walk stops counting here, so a huge tree cannot stall the hook.
WALK_CAP = 50_000
_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".tox",
                        ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache", "site-packages", ".next", "coverage",
                        "target", ".turbo", ".cache"})
_PY = re.compile(r"^(?:test_.*|.*_test)\.py$")
_JS = re.compile(r"^.*\.(?:test|spec)\.[cm]?[jt]sx?$")
_GO = re.compile(r"^.*_test\.go$")
_LANGUAGE = {"pytest": _PY, "go test": _GO}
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
_FOLDER_OPTION = re.compile(r"(?:^|\s)(?:--directory|--cwd|--prefix)(?:=|\s+)(\"[^\"]+\"|'[^']+'|\S+)")
_CD = re.compile(r"^\s*(?:cd|Set-Location|pushd|sl)\s+(?:-Path\s+|-LiteralPath\s+)?(\"[^\"]+\"|'[^']+'|\S+)\s*$", re.I)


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
    """The test files of ``runner``'s language under ``folder``, skipping vendored and build folders."""
    pattern = _LANGUAGE.get(runner, _JS)
    count = 0
    for _here, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        count += sum(1 for name in files if pattern.match(name))
        if count >= WALK_CAP:
            break
    return count


def _unquote(text: str) -> str:
    return text.strip("\"'")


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
    if not found:
        return cwd
    target = Path(_unquote(found.group(1)))
    return target if target.is_absolute() or cwd is None else cwd / target


def run_folder(segment: str, cwd: Path | None) -> Path | None:
    """The folder a runner starts in: ``uv run --directory X``, ``bun test --cwd X`` or ``npm --prefix X``.

    >>> run_folder("uv run --directory apps/export pytest tests", Path("/r")).as_posix()
    '/r/apps/export'
    >>> run_folder("pytest tests", Path("/r")).as_posix()
    '/r'
    """
    found = _FOLDER_OPTION.search(segment)
    if not found:
        return cwd
    folder = Path(_unquote(found.group(1)))
    return folder if folder.is_absolute() or cwd is None else cwd / folder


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


def _names_the_suite(target: str) -> bool:
    """With no folder to count in: True for the repository root or a top-level test folder, by name.

    >>> [_names_the_suite(t) for t in (".", "tests", "tests/unit", "tests/a_test.py")]
    [True, True, False, False]
    """
    if "::" in target or re.search(r"\.(py|[jt]sx?|mjs|cjs|go)$", target):
        return False
    parts = [p for p in target.replace("\\", "/").split("/") if p not in ("", ".")]
    return not parts or (len(parts) == 1 and parts[0].lower() in _SUITE_ROOT_NAMES)


def _named_files(target: str, base: Path, runner: str) -> int:
    path = _resolve(target, base)
    if path.is_dir():
        return count_test_files(path.resolve(), runner)
    return 1 if path.exists() else 0


def is_full_suite(runner: str, args: list[str], cwd: Path | None = None, *, kind: str | None = None) -> bool:
    """True when the run, as typed, runs at least half of its repository's suite.

    ``cwd`` is the folder the runner starts in (see ``run_folder`` and
    ``next_cwd``). With no ``cwd``, only names are judged: no target, the
    repository root, or a top-level test folder. ``kind`` is the ``--kind``
    of a ``jacked tests run`` wrapper, and ``full`` always counts.

    >>> is_full_suite("pytest", ["-q", "-n", "auto"])
    True
    >>> is_full_suite("pytest", ["tests/unit/test_a.py", "-q"])
    False
    >>> is_full_suite("pytest", ["tests", "-k", "slot"])
    False
    >>> is_full_suite("vitest", ["run"])
    True
    >>> is_full_suite("go test", ["./..."])
    True
    >>> is_full_suite("pytest", ["tests/unit/test_a.py"], kind="full")
    True
    >>> is_full_suite("pytest", ["--version"]) or is_full_suite("pytest", ["--collect-only", "-q"])
    False
    """
    if kind == "full":
        return True
    if _NOT_A_RUN.intersection(args):
        return False
    targets, filtered = _targets(runner, args)
    if filtered:
        return False
    if runner == "go test":
        return targets == ["./..."]
    if runner.startswith("cargo"):
        return not targets
    if cwd is None:
        return not targets or all(_names_the_suite(t) for t in targets)
    return _share_is_full(runner, targets, cwd)


def _share_is_full(runner: str, targets: list[str], cwd: Path) -> bool:
    first = Path(targets[0].split("::", 1)[0]) if targets else cwd
    root = repo_root(first if first.is_absolute() else cwd / first) or repo_root(cwd)
    if root is None:
        return not targets or all(_names_the_suite(t) for t in targets)
    total = count_test_files(root, runner)
    if total < MIN_FILES:
        return False
    if not targets:
        return True
    folders = [t for t in targets if _resolve(t, cwd).is_dir()]
    if not folders:
        return False  # a list of files is a choice, never the lazy whole suite
    return sum(_named_files(t, cwd, runner) for t in targets) * 2 >= total


def _resolve(target: str, base: Path) -> Path:
    path = Path(target.split("::", 1)[0])
    return path if path.is_absolute() else base / path
