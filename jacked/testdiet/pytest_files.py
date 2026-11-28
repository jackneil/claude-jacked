"""Which pytest files are test files: the ``python_files`` patterns of the project's own pytest config (ruling 41).

A pytest test in a ``.py`` file that no pattern names is an in-source test:
the file holds production code, so a batch never deletes it
(``deletions``). The config comes from the before tree of the batch. The
search goes from the gate folder up to the top, as pytest 9 does
(``_pytest.config.findpaths.locate_config``): in each folder, the first of
``CONFIG_NAMES`` that holds pytest config is the config.

- ``pytest.toml`` and ``.pytest.toml``: the ``[pytest]`` table. The file is
  the config also when the table is empty.
- ``pytest.ini`` and ``.pytest.ini``: the ``[pytest]`` section. The file is
  the config also with no section.
- ``pyproject.toml``: ``[tool.pytest]`` (TOML mode) or
  ``[tool.pytest.ini_options]``.
- ``tox.ini``: the ``[pytest]`` section. ``setup.cfg``: ``[tool:pytest]``.

With no config, the patterns are the pytest default (``test_*.py``,
``*_test.py``). A config that cannot be read fails closed to the default.
A pattern that matches a plainly production name of ``PROBE_NAMES``
(``*.py``, ``?*.py``, ``[!t]*.py``) names production files too, so it
names no test file: a file that only it matches is in-source (the ruling
41 amendment, from a security review of the first rule, which read the
syntax of the pattern and missed ``?*.py``). A pattern matches as pytest's
``fnmatch_ex`` does: a pattern with no ``/`` matches the file name, and
one with a ``/`` matches the end of the path.
"""

from __future__ import annotations

import configparser
import fnmatch
import shlex
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from jacked.testdiet import tree

#: The pytest config files of one folder, in the order of pytest 9 (``locate_config``).
CONFIG_NAMES = ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
#: The ``python_files`` default of pytest.
DEFAULT_PATTERNS = ("test_*.py", "*_test.py")
#: Plainly production file names. A python_files pattern that matches one of them names production code,
#: so it is dropped and fails closed. Each name is here for a reason:
#: ``__init__.py`` (a package), ``conftest.py`` (pytest's own fixtures, never a test module),
#: ``setup.py`` (packaging), ``models.py`` and ``views.py`` (a Django app), ``calc.py`` (the sample
#: production module of these tests), ``main.py`` and ``app.py`` (an entry point), ``utils.py`` (a
#: helper), ``settings.py`` (configuration), and ``a.py`` (a name with one letter: a pattern that
#: matches it matches almost any name).
PROBE_NAMES = ("__init__.py", "conftest.py", "setup.py", "models.py", "views.py", "calc.py", "main.py", "app.py",
               "utils.py", "settings.py", "a.py")
#: The folders that the probe names sit in for a pattern with a ``/``: the top, a source folder, a nested package.
_PROBE_FOLDERS = ("", "src/", "src/pkg/sub/")


class _Unreadable(ValueError):
    """A pytest config that pytest itself would refuse, or that cannot be parsed."""


@dataclass(frozen=True)
class FileRule:
    """The patterns that name the pytest test files of a gate, and the source of the patterns."""

    patterns: tuple[str, ...]
    #: The config file (a path from the top), or a text for the default.
    source: str

    def is_test_file(self, path: str) -> bool:
        """True when a pattern names ``path`` (a path from the top of the work tree).

        >>> FileRule(DEFAULT_PATTERNS, "default").is_test_file("tests/test_a.py")
        True
        >>> FileRule(("tests/check_*.py",), "x").is_test_file("app/tests/check_a.py")
        True
        """
        name = PurePosixPath(path).name
        for pattern in self.patterns:
            if "/" not in pattern and fnmatch.fnmatch(name, pattern):
                return True
            if "/" in pattern and fnmatch.fnmatch(f"/{path}", f"*/{pattern}"):
                return True
        return False

    def shown(self) -> str:
        """The patterns and their source, for a line: ``test_*.py *_test.py of the pytest default``."""
        return f"{' '.join(self.patterns) or 'no pattern'} of {self.source}"


def file_rule(top: Path, tree_hash: str, folder: str) -> FileRule:
    """The test-file patterns of a gate in ``folder`` (from the top), from the config in the tree ``tree_hash``."""
    for directory in _folders(folder):
        for name in CONFIG_NAMES:
            path = name if directory == "." else f"{directory}/{name}"
            code, data = tree.git(Path(top), "cat-file", "blob", f"{tree_hash}:{path}")
            if code != 0:
                continue
            try:
                found = _config(name, data)
            except _Unreadable:
                return FileRule(DEFAULT_PATTERNS, f"the pytest default, because {path} cannot be read")
            if found is not None:
                return FileRule(_patterns(found.get("python_files")), path)
    return FileRule(DEFAULT_PATTERNS, "the pytest default")


def _folders(folder: str) -> list[str]:
    """The gate folder and each folder above it, up to the top (".").

    >>> _folders("a/b"), _folders(".")
    (['a/b', 'a', '.'], ['.'])
    """
    parts = [part for part in PurePosixPath(folder or ".").parts if part != "."]
    return ["/".join(parts[:end]) for end in range(len(parts), 0, -1)] + ["."]


def _config(name: str, data: bytes) -> dict | None:
    """The pytest config of one file, or None when the file holds none (pytest then reads on)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Unreadable(str(exc)) from None
    if name.endswith(".toml"):
        try:
            value = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise _Unreadable(str(exc)) from None
        if name in ("pytest.toml", ".pytest.toml"):
            return dict(value.get("pytest") or {})
        tool = value.get("tool", {}).get("pytest", {})
        native = {key: item for key, item in tool.items() if key != "ini_options"}
        if native and tool.get("ini_options") is not None:
            raise _Unreadable("pytest refuses [tool.pytest] and [tool.pytest.ini_options] in one file")
        return native or (dict(tool["ini_options"]) if tool.get("ini_options") is not None else None)
    parser = configparser.ConfigParser(interpolation=None, strict=False, comment_prefixes=("#", ";"))
    parser.optionxform = str  # pytest keys are case-sensitive
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise _Unreadable(str(exc)) from None
    section = "tool:pytest" if name == "setup.cfg" else "pytest"
    if name == "setup.cfg" and parser.has_section("pytest"):
        raise _Unreadable("pytest refuses a [pytest] section in setup.cfg")
    if parser.has_section(section):
        return dict(parser.items(section))
    return {} if name in ("pytest.ini", ".pytest.ini") else None


def _patterns(value) -> tuple[str, ...]:
    """The test-file patterns of a ``python_files`` value, with each pattern that names production code left out.

    >>> _patterns(None), _patterns("tests.py  test_*.py"), _patterns(["*.py", "check_*.py"]), _patterns("?*.py")
    (('test_*.py', '*_test.py'), ('tests.py', 'test_*.py'), ('check_*.py',), ())
    """
    if value is None:
        return DEFAULT_PATTERNS
    if isinstance(value, str):
        try:
            items = shlex.split(value)  # pytest reads python_files with the "args" type
        except ValueError:
            return DEFAULT_PATTERNS
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        items = value
    else:
        return DEFAULT_PATTERNS
    return tuple(item for item in items if not names_production(item))


def names_production(pattern: str) -> bool:
    """True when ``pattern`` matches a name of ``PROBE_NAMES`` (in a probe folder, for a pattern with a ``/``).

    >>> [names_production(p) for p in ("*.py", "?*.py", "[!t]*.py", "test_*.py", "tests.py", "*_test.py")]
    [True, True, True, False, False, False]
    """
    probe = FileRule((pattern,), "probe")
    return any(probe.is_test_file(folder + name) for folder in _PROBE_FOLDERS for name in PROBE_NAMES)
