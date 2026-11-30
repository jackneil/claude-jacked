"""The git process of ``jacked tests``: one call of git, its errors, and the lines of its output.

``tree`` imports each name of this module and gives it again, so a caller
reads them from ``tree``. Each call runs through ``git_guard.run_git`` with
``git_guard.GIT_CONFIG_OVERRIDE_ARGS``.

``command_scope`` keeps the answers of the questions that ``scoped`` asks
(the top and the common git directory of a folder) for one ``jacked tests``
command: each command asks them many times, and they do not change while it
runs. No answer outlives the command.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path

from jacked import git_guard
from jacked.findbin import find_bin
from jacked.git_env import clean_git_env
from jacked.public_errors import describe
from jacked.testdiet.model import git_name

# The time that one git call can take. ``git add -A`` hashes each changed file
# of the work tree, so a large checkout needs minutes, not seconds. The limit
# only stops a git that hangs; no data is dropped.
_GIT_TIMEOUT_S = 600.0
# The longest git error text that a printed line holds (a message, not data).
DETAIL_CHARS = 300


class TreeError(RuntimeError):
    """Git cannot give the answer (for example, a tree object is not in the repository)."""


class GitMissing(TreeError):
    """No git program is on PATH."""


class GitTimeout(TreeError):
    """A git call did not end within its time limit."""


class GitRefused(TreeError):
    """git refuses the repository because another user owns it (``safe.directory``)."""


class NotAWorkTree(TreeError):
    """The folder is not in the work tree of a git repository."""


#: The one text for a folder that is not in a work tree.
NOT_IN_WORK_TREE = "this folder is not in the work tree of a git repository"


class _All:
    """A git_guard consumer that keeps the whole output."""

    def __init__(self) -> None:
        self.data = bytearray()

    def feed(self, chunk: bytes) -> bool:
        self.data += chunk
        return True

    def close(self) -> None:
        return None


def git(cwd: Path, *args: str, env: Mapping[str, str] | None = None,
        stderr=None, stdin=None) -> tuple[int, bytes]:
    """Run git in ``cwd`` and return the exit code and the output.

    Each call has ``GIT_OPTIONAL_LOCKS=0``, so a read never writes the real
    index. The inherited environment loses the variables that select a
    repository (``jacked.git_env``), so ``-C <cwd>`` selects it; ``env`` is
    added after that, so a caller can still give an index or an object
    folder for one call. A git that cannot start raises ``TreeError``. ``stderr`` is a
    binary file for the error text of git; with no value it is discarded.
    ``stdin`` is a binary file that git reads; with no value it is empty.
    """
    code, data = git_buffer(cwd, *args, env=env, stderr=stderr, stdin=stdin)
    return code, bytes(data)


#: The git of macOS that runs ``xcrun`` before each git process: about twice the cost of the git that it runs.
_MACOS_SHIM = "/usr/bin/git"
#: The time that ``xcrun --find git`` can take. On a time-out the shim stays.
_XCRUN_TIMEOUT_S = 5.0
#: The git that the shim runs, found one time for each process (the shim itself when xcrun gives no answer).
_DIRECT: dict[str, str] = {}


def _on_macos() -> bool:
    return sys.platform == "darwin"


def git_program() -> str | None:
    """The git program of each call: ``find_bin("git")``, or None when there is no git.

    On macOS, ``/usr/bin/git`` is a shim that runs ``xcrun`` before the git of
    the developer folder, at each call. ``xcrun --find git`` names that git
    one time for each process, and each call then starts it directly. It is
    the same program that the shim runs. When xcrun fails, times out, or
    names no usable program, the shim stays.
    """
    found = find_bin("git")
    if found != _MACOS_SHIM or not _on_macos():
        return found
    if found not in _DIRECT:
        _DIRECT[found] = _xcrun_git() or found
    return _DIRECT[found]


def _xcrun_git() -> str | None:
    """The git that ``xcrun --find git`` names, or None."""
    try:
        proc = subprocess.run(["/usr/bin/xcrun", "--find", "git"], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=_XCRUN_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    path = proc.stdout.strip()
    if proc.returncode != 0 or not os.path.isabs(path) or path == _MACOS_SHIM or not os.access(path, os.X_OK):
        return None
    return path


def git_buffer(cwd: Path, *args: str, env: Mapping[str, str] | None = None,
               stderr=None, stdin=None) -> tuple[int, bytearray]:
    """``git``, with the output as the one buffer that holds it: no copy, for a large output."""
    binary = git_program()
    if binary is None:
        raise GitMissing("git is not installed: no git program is on PATH")
    full_env = clean_git_env()
    full_env.update(env or {})
    full_env["GIT_OPTIONAL_LOCKS"] = "0"
    out = _All()
    argv = [binary, "-C", str(cwd), *git_guard.GIT_CONFIG_OVERRIDE_ARGS, *args]
    try:
        rest = list(args)
        while rest[:1] == ["-c"]:
            rest = rest[2:]
        code = git_guard.run_git(argv, name=rest[0] if rest else "git",
                                 env=full_env, timeout=_GIT_TIMEOUT_S, consumer=out, stderr=stderr,
                                 stdin=stdin)
    except subprocess.TimeoutExpired as exc:
        raise GitTimeout(f"git did not answer in {int(_GIT_TIMEOUT_S)} seconds") from exc
    except OSError as exc:
        raise TreeError(f"git did not run: {describe(exc)}") from exc
    return code, out.data


def git_detail(text: str) -> str:
    """The one line of git's error text that a message prints, cut at ``DETAIL_CHARS``: the first
    ``error:`` line, else ``fatal:``, else ``warning:``, else the first line that is not empty. git's
    error() names the cause (``error: open("a.txt"): Permission denied``), and die() then sums up
    (``fatal: adding files failed``); a CRLF ``warning:`` notice can come before both."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for tag in ("error:", "fatal:", "warning:"):
        found = next((line for line in lines if line.startswith(tag)), None)
        if found is not None:
            return found[:DETAIL_CHARS]
    return lines[0][:DETAIL_CHARS] if lines else ""


def output_lines(data: bytes, decode=git_name) -> list[str]:
    """The lines of git output that are not empty, as text (``git_os_path`` for a path that goes to the OS)."""
    return [decode(line) for line in data.splitlines() if line]


#: A spec that names fixed content: a full object ID, then ``^{tree}``, ``^{commit}`` or ``:<path>``. The path has no
#: line end, no CR and no NUL: ``git cat-file --batch-check`` drops a CR before the line end, and ``rev-parse`` does not.
_FIXED_SPEC_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})(?:\^\{(?:tree|commit)\}|:[^\n\r\x00]*)", re.ASCII)
#: An object name in the output of ``git cat-file --batch-check=%(objectname)``.
_OBJECT_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}", re.ASCII)


def rev(cwd: Path, spec: str) -> str | None:
    """Return the object name that ``spec`` names, or None when it names no object.

    A spec that starts with "-" (one that a user typed) comes after
    ``--end-of-options``, so git never reads it as an option. In a
    ``command_scope``, the object of a fixed spec (``_FIXED_SPEC_RE``) is
    kept for the command, as ``prefetch`` keeps it. A spec that names no
    object is asked again each time, so each error path runs as before.
    """
    answers = _SCOPE.get()
    key = ("rev " + spec, os.path.abspath(cwd))
    if answers is not None and key in answers:
        return answers[key]
    end = ("--end-of-options",) if spec.startswith("-") else ()
    code, out = git(cwd, "rev-parse", "--verify", "-q", *end, spec)
    lines = output_lines(out)
    found = lines[0] if code == 0 and len(lines) == 1 else None
    if answers is not None and found is not None and _FIXED_SPEC_RE.fullmatch(spec):
        answers[key] = found
    return found


def prefetch(cwd: Path, specs: Iterable[str]) -> None:
    """In a ``command_scope``, read the objects of the fixed specs ``specs`` with one ``git cat-file --batch-check``.

    ``rev`` then gives each one with no git process. Outside a scope, or
    for fewer than two specs, it does nothing. A spec that names no object
    is not kept, and a failed read keeps nothing: ``rev`` asks git again.
    """
    answers = _SCOPE.get()
    if answers is None:
        return
    folder = os.path.abspath(cwd)
    todo = sorted({spec for spec in specs if _FIXED_SPEC_RE.fullmatch(spec)
                   and ("rev " + spec, folder) not in answers})
    if len(todo) < 2:
        return
    with tempfile.TemporaryFile() as names:
        # A name that is not UTF-8 (git_name keeps its byte as a lone surrogate) goes to git as that byte, as argv does.
        names.write("".join(f"{spec}\n" for spec in todo).encode("utf-8", "surrogateescape"))
        names.seek(0)
        code, out = git(cwd, "cat-file", "--batch-check=%(objectname)", stdin=names)
    lines = out.decode("utf-8", "replace").splitlines()
    if code != 0 or len(lines) != len(todo):
        return
    for spec, line in zip(todo, lines):
        if _OBJECT_RE.fullmatch(line):
            answers[("rev " + spec, folder)] = line


#: The answers of one command (``command_scope``): (the question, the absolute folder) to the answer. None outside it.
_SCOPE: contextvars.ContextVar[dict | None] = contextvars.ContextVar("jacked_tests_scope", default=None)


@contextlib.contextmanager
def command_scope() -> Iterator[None]:
    """Keep the answers of ``scoped`` until the end of this ``with``.

    The ``jacked tests`` group enters it for each command, so a command asks
    git one time for each folder. An error is not kept. When the ``with``
    ends, each answer goes.
    """
    token = _SCOPE.set({})
    try:
        yield
    finally:
        _SCOPE.reset(token)


def scoped(question: str, cwd: Path, read: Callable[[], Path]) -> Path:
    """The answer of ``read`` for ``cwd``, kept in the scope of the command when there is one."""
    answers = _SCOPE.get()
    if answers is None:
        return read()
    key = (question, os.path.abspath(cwd))
    if key not in answers:
        answers[key] = read()
    return answers[key]


def remember(question: str, cwd: Path, answer: Path) -> None:
    """Keep ``answer`` as the answer of ``scoped(question, cwd, ...)`` in the scope of the command, when there is one.

    A read that gets two answers from one git call (the top and the common git
    directory) keeps the second one, so ``scoped`` asks git no second time.
    """
    answers = _SCOPE.get()
    if answers is not None:
        answers.setdefault((question, os.path.abspath(cwd)), answer)
