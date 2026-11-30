"""Which test runner a shell command starts, and whether it runs a whole suite.

``jacked tests load`` reads the commands of past sessions with these rules,
and the ``test_governor`` hook reads the command of a subagent before it runs.
Both need the same answers, so the rules live here once. The module uses the
standard library only: the hook loads it on each matching Bash call, and the
replay script loads it from a checkout with nothing installed.

A command counts as a test run only when a runner is the program that a
segment of it invokes. A command that only mentions one (``grep pytest``, a
commit message, ``jacked tests seen -- pytest``) is not a run.
"""

from __future__ import annotations

import re
from pathlib import Path

#: The separators between the commands of one shell line.
SPLIT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")

#: Runners that spread over every core unless told otherwise.
PARALLEL_BY_DEFAULT = frozenset({"jest", "vitest", "go test", "cargo test", "cargo nextest", "playwright test"})

_WRAPPER_OPTS_WITH_VALUE = frozenset({"--project", "--directory", "--with", "--python", "--package", "--group", "-p"})
_PREFIX_PROGRAMS = frozenset({"npx", "pnpx", "bunx", "timeout", "nice", "env", "command", "exec", "time"})
#: pytest options whose value is the next argument, so it is not a target.
_PYTEST_OPTS_WITH_VALUE = frozenset({
    "-n", "-k", "-m", "-p", "-c", "-o", "-W", "--dist", "--maxfail", "--deselect", "--ignore", "--ignore-glob",
    "--rootdir", "--basetemp", "--junitxml", "--junit-xml", "--confcutdir", "--timeout", "--durations",
    "--tb", "--maxprocesses", "--import-mode", "--log-level", "--cov", "--cov-report", "--testmon-env",
})
#: pytest options that select a part of the suite.
_PYTEST_FILTERS = frozenset({"-k", "-m", "--lf", "--last-failed", "--deselect", "--sw", "--stepwise"})
#: Folders whose whole content is "the suite" when a run names them.
_SUITE_ROOT_NAMES = frozenset({"tests", "test", "spec", "specs", "__tests__"})


def _base(token: str) -> str:
    """The program name of a token, without its folder, its quotes or a Windows suffix.

    >>> _base('"C:/Users/x/.conda/envs/a/python.exe"')
    'python'
    >>> _base("npx.cmd")
    'npx'
    """
    name = re.split(r"[\\/]", token.strip("\"'"))[-1].lower()
    return name[:-4] if name.endswith((".exe", ".cmd", ".bat")) else name


def _unwrap(toks: list[str]) -> list[str]:
    """Drop what starts the runner: env assignments, ``uv run``, ``npx``, ``python -m``, ``jacked tests run --``."""
    while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
        toks = toks[1:]
    changed = True
    while toks and changed:
        changed = False
        first = _base(toks[0])
        if first == "jacked" and toks[1:3] == ["tests", "run"] and "--" in toks:
            toks, changed = toks[toks.index("--") + 1:], True
        elif first in ("uv", "poetry", "pdm", "hatch", "rye") and len(toks) > 1 and toks[1] == "run":
            toks, changed = toks[2:], True
            while toks and toks[0].startswith("-"):
                opt = toks.pop(0)
                if opt in _WRAPPER_OPTS_WITH_VALUE and toks:
                    toks.pop(0)
        elif first in _PREFIX_PROGRAMS:
            toks, changed = toks[1:], True
            while toks and (toks[0].startswith("-") or re.match(r"^\d+[smh]?$", toks[0])):
                toks = toks[1:]
        elif first.startswith("python") and len(toks) > 2 and toks[1] == "-m":
            toks, changed = toks[2:], True
        elif first.startswith("python") and len(toks) > 1 and toks[1] in ("-I", "-u", "-B", "-X"):
            toks, changed = [toks[0]] + toks[2 + (toks[1] == "-X"):], True
    return toks


def runner_of(segment: str) -> tuple[str, list[str]] | None:
    """Return (runner, args) when one command segment runs a test runner, else None.

    >>> runner_of("uv run --project C:/x python -m pytest -n auto tests")[0]
    'pytest'
    >>> runner_of("grep -rn pytest tests") is None
    True
    >>> runner_of("npx vitest run src/a.test.ts")[0]
    'vitest'
    >>> runner_of("jacked tests seen -- uv run python -m pytest") is None
    True
    >>> runner_of("jacked tests run --kind full -- uv run python -m pytest tests")
    ('pytest', ['tests'])
    >>> runner_of("bun test libs/a.spec.ts")
    ('bun test', ['libs/a.spec.ts'])
    >>> runner_of("FOO=1 go test ./...")
    ('go test', ['./...'])
    """
    toks = _unwrap(segment.split())
    if not toks:
        return None
    first, rest = _base(toks[0]), toks[1:]
    if first in ("pytest", "py.test"):
        return "pytest", rest
    if first in ("vitest", "jest"):
        return first, rest
    if first in ("npm", "pnpm", "yarn", "bun") and rest:
        if rest[0] == "test":
            return f"{first} test", rest[1:]
        if rest[0] == "run" and len(rest) > 1 and rest[1].startswith("test"):
            return f"{first} test", rest[2:]
        if rest[0] == "exec" and len(rest) > 1 and _base(rest[1]) in ("vitest", "jest"):
            return _base(rest[1]), rest[2:]
    if first == "go" and rest[:1] == ["test"]:
        return "go test", rest[1:]
    if first == "cargo" and rest[:1] in (["test"], ["nextest"]):
        return f"cargo {rest[0]}", rest[1:]
    if first == "playwright" and rest[:1] == ["test"]:
        return "playwright test", rest[1:]
    return None


def runs_in(command: str) -> list[tuple[str, list[str]]]:
    """Every test run that a shell line starts, in order.

    >>> [r for r, _ in runs_in("cd x && pytest tests/a.py; npm test")]
    ['pytest', 'npm test']
    """
    return [found for found in (runner_of(seg) for seg in SPLIT.split(command)) if found]


def is_parallel(runner: str, args: list[str]) -> bool:
    """True when the run spreads over the cores: pytest with ``-n``, or a runner that does so by default.

    >>> is_parallel("pytest", ["-n", "auto", "tests"])
    True
    >>> is_parallel("pytest", ["-n", "1", "tests"])
    False
    >>> is_parallel("vitest", ["run"])
    True
    """
    if runner in PARALLEL_BY_DEFAULT:
        return True
    joined = " ".join(args)
    return bool(re.search(r"(?:^|\s)-n\s*(?:auto|logical|[2-9]|\d\d)\b", joined) or re.search(r"-n(?:auto|\d\d|[2-9])\b", joined))


def _pytest_targets(args: list[str]) -> tuple[list[str], bool]:
    """The positional targets of a pytest run, and whether an option filters the suite."""
    targets: list[str] = []
    filtered = False
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg in _PYTEST_FILTERS or arg.split("=", 1)[0] in _PYTEST_FILTERS:
            filtered = True
        if arg.startswith("-"):
            skip = arg in _PYTEST_OPTS_WITH_VALUE
            continue
        targets.append(arg.strip("\"'"))
    return targets, filtered


def repo_root(cwd: Path) -> Path | None:
    """The nearest folder at or above ``cwd`` that holds ``.git``, or None.

    >>> repo_root(Path("/")) is None or isinstance(repo_root(Path("/")), Path)
    True
    """
    try:
        here = cwd.resolve()
    except OSError:
        return None
    for folder in (here, *here.parents):
        if (folder / ".git").exists():
            return folder
    return None


def _names_the_suite(target: str, cwd: Path | None) -> bool:
    """True when a folder target is the repository root or a top-level test folder.

    A file, a node ID (``::``), or a folder deeper than one level below the
    repository is a part of the suite, not the suite.

    >>> _names_the_suite("tests/unit/test_a.py", None)
    False
    >>> _names_the_suite("tests", None)
    True
    >>> _names_the_suite("tests/unit", None)
    False
    >>> _names_the_suite(".", None)
    True
    """
    if "::" in target or re.search(r"\.(py|[jt]sx?|mjs|cjs)$", target):
        return False
    cleaned = target.replace("\\", "/").rstrip("/") or "/"
    if cwd is None:
        parts = [p for p in cleaned.split("/") if p not in ("", ".")]
        return not parts or (len(parts) == 1 and parts[0].lower() in _SUITE_ROOT_NAMES)
    path = Path(cleaned)
    path = path if path.is_absolute() else cwd / path
    root = repo_root(cwd)
    try:
        resolved = path.resolve()
    except OSError:
        return False
    if root is None:
        return resolved.name.lower() in _SUITE_ROOT_NAMES or resolved == cwd.resolve()
    if resolved == root:
        return True
    try:
        rel = resolved.relative_to(root)
    except ValueError:
        return False
    return len(rel.parts) == 1 and rel.parts[0].lower() in _SUITE_ROOT_NAMES


def is_full_suite(runner: str, args: list[str], cwd: Path | None = None, *, kind: str | None = None) -> bool:
    """True when the run, as typed, runs the whole suite of its repository.

    ``cwd`` is the folder the command runs in; with it, an absolute path to
    the repository's ``tests`` folder counts as the suite (the form a session
    uses when it may not change folder). Without it, only relative names are
    judged. ``kind`` is the ``--kind`` of a ``jacked tests run`` wrapper.

    >>> is_full_suite("pytest", ["-q", "-n", "auto"])
    True
    >>> is_full_suite("pytest", ["tests"])
    True
    >>> is_full_suite("pytest", ["tests/unit/test_a.py", "-q"])
    False
    >>> is_full_suite("pytest", ["tests", "-k", "slot"])
    False
    >>> is_full_suite("pytest", ["tests/unit"])
    False
    >>> is_full_suite("vitest", ["run"])
    True
    >>> is_full_suite("vitest", ["run", "src/a.test.ts"])
    False
    >>> is_full_suite("go test", ["./..."])
    True
    >>> is_full_suite("pytest", ["tests/unit/test_a.py"], kind="full")
    True
    """
    if kind == "full":
        return True
    if runner == "pytest":
        targets, filtered = _pytest_targets(args)
        if filtered:
            return False
        return not targets or all(_names_the_suite(t, cwd) for t in targets)
    positional = [a for a in args if not a.startswith("-") and a not in ("run", "watch", "--")]
    if any(a in ("-t", "--testNamePattern", "--grep", "-g", "--run") for a in args):
        return False
    if runner == "go test":
        return any(a.endswith("/...") for a in positional) and len(positional) == 1
    if runner.startswith("cargo"):
        return not positional
    return not positional or all(_names_the_suite(p, cwd) for p in positional)
