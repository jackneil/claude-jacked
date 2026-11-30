"""Which files are test files, and of which language: one rule for the suite governor and for ``affected``.

The governor counts a repository's test files to judge a run, and ``jacked
tests affected`` picks the test files of a change. When the two used
different rules, the governor could refuse ``npx vitest run`` over ``.mts``
tests that ``affected`` then never offered, and the subagent ran nothing.
Standard library only: the governor hook loads it.
"""

from __future__ import annotations

import re

_PY = re.compile(r"^(?:test_.*|.*_test)\.py$")
_JS = re.compile(r"^.*\.(?:test|spec)\.[cm]?[jt]sx?$")
_JS_EXT = re.compile(r"\.[cm]?[jt]sx?$")
_GO = re.compile(r"^.*_test\.go$")
#: The language of each runner's test files. Every other runner (vitest, jest, bun, npm test) runs JavaScript.
_LANGUAGE = {"pytest": "py", "go test": "go"}


def file_language(path: str) -> str | None:
    """The language of a test file ("py", "js" or "go"), or None when ``path`` is not a test file.

    A JavaScript or TypeScript file in a ``__tests__`` folder is a test file
    (jest's default), as is ``*.test.*`` and ``*.spec.*`` with any of
    ``js jsx ts tsx mjs cjs mts cts``.

    >>> paths = ("tests/test_a.py", "a_test.py", "web/a.spec.tsx", "web/a.test.mts", "src/__tests__/api.ts",
    ...          "x_test.go", "tests/util.py", "scripts/load_replay.py", "web/a.css")
    >>> [file_language(p) for p in paths]
    ['py', 'py', 'js', 'js', 'js', 'go', None, None, None]
    """
    folder, _, name = path.replace("\\", "/").rpartition("/")
    if _PY.match(name):
        return "py"
    if _GO.match(name):
        return "go"
    if _JS.match(name) or ("/__tests__/" in f"/{folder}/" and _JS_EXT.search(name)):
        return "js"
    return None


def language_of(runner: str) -> str | None:
    """The language of the test files that ``runner`` runs; None for a runner of another language (cargo).

    >>> language_of("pytest"), language_of("npm test"), language_of("cargo test")
    ('py', 'js', None)
    """
    if runner.startswith("cargo"):
        return None
    return _LANGUAGE.get(runner, "js")
