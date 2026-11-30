"""Which test runner a shell command starts.

``jacked tests load`` reads the commands of past sessions with these rules,
and the ``suite_governor`` hook reads the command of a subagent before it runs
(``suite_size`` then judges whether the run is a whole suite). Both need the
same answers, so the rules live here once, and so do the words that the
governor's ``if`` conditions are built from. The module uses the standard
library only: the hook loads it on each matching shell call, and the replay
script loads it from a checkout with nothing installed.

A command counts as a test run only when a runner is the program that a
segment of it invokes. A command that only mentions one (``grep pytest``, a
commit message, the body of a heredoc, ``jacked tests seen -- pytest``) is
not a run.

When the governor reads a command wrong, a miss is cheap (the governor is
opt-in, and the main session's gate still runs) and a false refusal blocks
real work. So the parsing stays small: it never guesses at escapes, and a
form it does not know is a miss, never a refusal.
"""

from __future__ import annotations

import re
import shlex

#: The tools whose commands hold test runs.
SHELL_TOOLS = ("Bash", "PowerShell")
#: The usual spellings of the commands that ``runner_of`` accepts: the governor's ``if`` conditions are built
#: from them, so Claude Code starts the hook for those commands. An unusual spelling (``npm.cmd test``, two
#: spaces) starts no hook: a miss, never a refusal.
HOOK_WORDS = ("pytest", "py.test", "vitest", "jest", "npm test", "npm run test", "pnpm test", "pnpm run test",
              "yarn test", "yarn run test", "bun test", "bun run test", "go test", "cargo test", "cargo nextest",
              "playwright test")

#: The separators between the commands of one shell line, outside quotes. A lone ``&`` (bash's background
#: operator, PowerShell's call operator) is one; ``2>&1`` and ``&>`` are redirections, not separators.
_SEPARATOR = re.compile(r"&&|\|\||;|\||\n|&(?![&>])")
_CONTINUATION = re.compile(r"(?:\\|`)\r?\n")
_HEREDOC = re.compile(r"<<-?\s*\\?(['\"]?)([A-Za-z_][\w-]*)\1")


def segments(command: str) -> list[str]:
    """The commands of one shell line: split at ``&&``, ``||``, ``;``, ``|``, ``&`` and line breaks outside quotes.

    A separator inside quotes is text (``grep -E "a|pytest |b"`` is one grep), a
    backslash or a backtick before a line break joins the lines, and the body
    of a heredoc is text, not commands. Escapes are not read: a quote after a
    backslash still opens or closes a quote, which can only hide a run.

    >>> segments('cd x && pytest tests | tail -5; echo done')
    ['cd x', 'pytest tests', 'tail -5', 'echo done']
    >>> segments('grep -E "FAIL|pytest |ok" log.txt')
    ['grep -E "FAIL|pytest |ok" log.txt']
    >>> segments("cat > notes.txt <<'EOF'\\npytest -n auto\\nEOF\\necho done")
    ["cat > notes.txt <<'EOF'", 'echo done']
    >>> segments('& "C:/py/python.exe" -m pytest 2>&1 &')
    ['"C:/py/python.exe" -m pytest 2>&1']
    >>> [part.split() for part in segments('pytest \\\\\\n  tests/unit')]
    [['pytest', 'tests/unit']]
    >>> segments("tr a-z A-Z <<< hi\\npytest -n auto"), segments("cat <<\\\\EOF\\npytest\\nEOF")
    (['tr a-z A-Z <<< hi', 'pytest -n auto'], ['cat <<\\\\EOF'])
    """
    command = _CONTINUATION.sub(" ", command)
    parts: list[str] = []
    heredocs: list[str] = []
    start = index = 0
    quote = ""
    while index < len(command):
        char = command[index]
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote = char
        else:
            here_string = command.startswith("<<<", index) or command[index - 1:index] == "<"
            heredoc = _HEREDOC.match(command, index) if command.startswith("<<", index) and not here_string else None
            if heredoc:
                heredocs.append(heredoc.group(2))
                index = heredoc.end()
                continue
            found = _SEPARATOR.match(command, index)
            if found and not (found.group() == "&" and command[index - 1:index] in ("<", ">")):
                parts.append(command[start:index].strip())
                start = index = _skip_bodies(command, found.end(), heredocs) if found.group() == "\n" else found.end()
                continue
        index += 1
    parts.append(command[start:].strip())
    return [part for part in parts if part]


def _skip_bodies(command: str, index: int, heredocs: list[str]) -> int:
    """The index after the bodies of the open heredocs (each ends at a line that holds only its word)."""
    while heredocs:
        end = re.compile(rf"^[ \t]*{re.escape(heredocs.pop(0))}[ \t]*\r?$", re.M).search(command, index)
        if end is None:
            heredocs.clear()
            return len(command)  # an unterminated body runs to the end
        index = end.end() + 1
    return index


#: Runners that spread over every core unless told otherwise.
PARALLEL_BY_DEFAULT = frozenset({"jest", "vitest", "go test", "cargo test", "cargo nextest", "playwright test"})

_WRAPPER_OPTS_WITH_VALUE = frozenset({"--project", "--directory", "--with", "--python", "--package", "--group", "-p",
                                      "--env-file", "--extra", "--index", "--index-url"})
_PREFIX_PROGRAMS = frozenset({"npx", "pnpx", "bunx", "timeout", "nice", "env", "command", "exec", "time", "&"})
_PYTHON_OPTS_WITH_VALUE = frozenset({"-X", "-W"})
_WRAPPER = re.compile(r"\bjacked(?:\.exe)?[\"']?\s+tests\s+run\b(.*?)\s--(?:\s|$)", re.I)


def _tokens(segment: str) -> list[str]:
    """The words of one segment. A quoted path with spaces stays one word, with its quotes.

    >>> _tokens('"C:/Program Files/py/python.exe" -m pytest -q')
    ['"C:/Program Files/py/python.exe"', '-m', 'pytest', '-q']
    """
    try:
        return shlex.split(segment, posix=False)
    except ValueError:  # an unclosed quote
        return segment.split()


def _base(token: str) -> str:
    """The program name of a token, without its folder, its quotes or a Windows suffix.

    >>> _base('"C:/Users/x/.conda/envs/a/python.exe"')
    'python'
    >>> _base("npx.cmd")
    'npx'
    """
    name = re.split(r"[\\/]", token.strip("\"'"))[-1].lower()
    return name[:-4] if name.endswith((".exe", ".cmd", ".bat")) else name


def _after_python(toks: list[str]) -> list[str] | None:
    """The words after ``python [options] -m``, or None when the interpreter runs no module."""
    rest = toks[1:]
    while rest and rest[0].startswith("-") and rest[0] not in ("-m", "-c"):
        rest = rest[2:] if rest[0] in _PYTHON_OPTS_WITH_VALUE else rest[1:]
    return rest[1:] if len(rest) > 1 and rest[0] == "-m" else None


def _unwrap(toks: list[str]) -> list[str]:
    """Drop what starts the runner: env assignments, ``uv run``, ``npx``, ``python -m``, a jacked wrapper."""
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
        elif first.startswith("python") or first == "py":
            module = _after_python(toks)
            if module is not None:
                toks, changed = module, True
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
    >>> runner_of("bun test libs/a.spec.ts"), runner_of("yarn run test:unit")
    (('bun test', ['libs/a.spec.ts']), ('yarn test', []))
    >>> runner_of("FOO=1 go test ./...")
    ('go test', ['./...'])
    >>> runner_of('"C:/Program Files/py/python.exe" -X utf8 -m pytest -q')
    ('pytest', ['-q'])
    >>> runner_of("py -3.12 -m pytest tests")
    ('pytest', ['tests'])
    """
    toks = _unwrap(_tokens(segment))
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

    Read it only for a segment that ``runner_of`` found a runner in: a
    command that only quotes a wrapper (a grep, a commit message) is not one.

    >>> wrapper_kind("jacked tests run --kind full -- pytest tests/unit/test_a.py")
    'full'
    >>> wrapper_kind('"C:/b/jacked.exe" tests run --kind=targeted -- pytest tests')
    'targeted'
    >>> wrapper_kind("pytest --kind full") is None
    True
    """
    found = _WRAPPER.search(segment)
    kind = re.search(r"--kind[\s=]+(\w+)", found.group(1)) if found else None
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
