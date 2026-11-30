"""Which test runner a shell command starts.

``jacked tests load`` reads the commands of past sessions with these rules,
and the ``suite_governor`` hook reads the command of a subagent before it runs
(``suite_size`` then judges whether the run is a whole suite). Both need the
same answers, so the rules live here once. The module uses the
standard library only: the hook loads it on each matching Bash call, and the
replay script loads it from a checkout with nothing installed.

A command counts as a test run only when a runner is the program that a
segment of it invokes. A command that only mentions one (``grep pytest``, a
commit message, ``jacked tests seen -- pytest``) is not a run.
"""

from __future__ import annotations

import re

#: The separators between the commands of one shell line, outside quotes.
_SEPARATOR = re.compile(r"&&|\|\||;|\||\n")


def segments(command: str) -> list[str]:
    """The commands of one shell line: split at ``&&``, ``||``, ``;``, ``|`` and line breaks outside quotes.

    A separator inside quotes is text (``grep -E "a|pytest |b"`` is one grep).

    >>> segments('cd x && pytest tests | tail -5; echo done')
    ['cd x', 'pytest tests', 'tail -5', 'echo done']
    >>> segments('grep -E "FAIL|pytest |ok" log.txt')
    ['grep -E "FAIL|pytest |ok" log.txt']
    """
    parts: list[str] = []
    start = index = 0
    quote = ""
    while index < len(command):
        char = command[index]
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        else:
            found = _SEPARATOR.match(command, index)
            if found:
                parts.append(command[start:index].strip())
                start = index = found.end()
                continue
        index += 1
    parts.append(command[start:].strip())
    return [part for part in parts if part]

#: Runners that spread over every core unless told otherwise.
PARALLEL_BY_DEFAULT = frozenset({"jest", "vitest", "go test", "cargo test", "cargo nextest", "playwright test"})

_WRAPPER_OPTS_WITH_VALUE = frozenset({"--project", "--directory", "--with", "--python", "--package", "--group", "-p"})
_PREFIX_PROGRAMS = frozenset({"npx", "pnpx", "bunx", "timeout", "nice", "env", "command", "exec", "time"})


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


def wrapper_kind(segment: str) -> str | None:
    """The ``--kind`` of a ``jacked tests run`` wrapper in one segment, or None.

    >>> wrapper_kind("jacked tests run --kind full -- pytest tests/unit/test_a.py")
    'full'
    >>> wrapper_kind("jacked tests run --kind=targeted -- pytest tests") is None
    False
    >>> wrapper_kind("pytest --kind full") is None
    True
    """
    found = re.search(r"\bjacked(?:\.exe)?\"?\s+tests\s+run\b(.*?)\s--(?:\s|$)", segment, re.I)
    if not found:
        return None
    kind = re.search(r"--kind[\s=]+(\w+)", found.group(1))
    return kind.group(1) if kind else None


def runs_in(command: str) -> list[tuple[str, list[str]]]:
    """Every test run that a shell line starts, in order.

    >>> [r for r, _ in runs_in("cd x && pytest tests/a.py; npm test")]
    ['pytest', 'npm test']
    """
    return [found for found in (runner_of(seg) for seg in segments(command)) if found]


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
