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

An INI file is read with the rules of iniconfig (``pytest_ini``), as pytest
reads it: an inline comment stays in the value. A value is read as pytest
reads it in its mode: in INI mode a text is split as a shell splits it
(``shlex``), and in TOML mode (``pytest.toml``, ``[tool.pytest]``) it must
be a list of texts.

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

import fnmatch
import functools
import os
import shlex
import sys
import tomllib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath

from jacked.testdiet import pytest_ini, treefiles
from jacked.testdiet.model import one_line

#: The pytest config files of one folder, in the order of pytest 9 (``locate_config``).
CONFIG_NAMES = ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
#: The ``python_files`` default of pytest.
DEFAULT_PATTERNS = ("test_*.py", "*_test.py")
#: The ``--doctest-glob`` default of pytest (``_pytest/doctest.py``: ``getoption("doctestglob") or ["test*.txt"]``).
DEFAULT_DOCTEST_GLOBS = ("test*.txt",)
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


class ConfigReadError(RuntimeError):
    """A pytest config file that the tree holds and git cannot read. The check stops: it fails closed (R4-6)."""


class _Unreadable(ValueError):
    """A pytest config that pytest itself would refuse, or that cannot be parsed."""


@dataclass(frozen=True)
class FileRule:
    """The patterns that name the pytest test files of a gate, and the source of the patterns.

    ``doctest_globs`` name the test files that are not ``.py``: doctest text
    files (R3-4). They are each ``--doctest-glob`` of the ``addopts`` of the
    config, or the default ``test*.txt`` when it gives none, as in pytest. A glob of the gate
    command is not known (a record holds the SHA-256 of the command, never
    its text), so a file that only such a glob names is in-source: it fails
    closed. A glob that names a production probe name (``*``, ``?*``) names
    each file, so it is left out, as a ``python_files`` pattern is (R5-7).
    """

    patterns: tuple[str, ...]
    #: The config file (a path from the top), or a text for the default.
    source: str
    doctest_globs: tuple[str, ...] = DEFAULT_DOCTEST_GLOBS
    #: The absolute path of the top of the work tree: a pattern with a "/" matches the absolute path, as in pytest.
    top: str = "/"

    def is_test_file(self, path: str) -> bool:
        """True when a pattern names ``path`` (a path from the top of the work tree).

        >>> FileRule(DEFAULT_PATTERNS, "default").is_test_file("tests/test_a.py")
        True
        >>> FileRule(("tests/check_*.py",), "x").is_test_file("app/tests/check_a.py")
        True
        """
        return _matches(self.patterns, path, self.top)

    def names(self, path: str) -> bool:
        """True when the rule names ``path`` as a test file: ``python_files`` for ``.py``, the doctest globs else.

        >>> rule = FileRule(DEFAULT_PATTERNS, "default")
        >>> rule.names("docs/test_guide.txt"), rule.names("README.md"), rule.names("src/calc.py")
        (True, False, False)
        """
        return self.is_test_file(path) if path.endswith(".py") else _matches(self.doctest_globs, path, self.top)

    def shown(self, path: str = "x.py") -> str:
        """The patterns for ``path`` and their source, for a line: ``test_*.py *_test.py of the pytest default``."""
        patterns = self.patterns if path.endswith(".py") else self.doctest_globs
        return f"{' '.join(patterns) or 'no pattern'} of {self.source}"


def _matches(patterns: tuple[str, ...], path: str, top: str = "/") -> bool:
    """pytest's ``fnmatch_ex`` (``_pytest/pathlib.py:419-452`` of the pinned pytest 9.0.3) on ``top/path``.

    A pattern with no path separator matches the file name. A pattern with
    one matches the whole path, which pytest gives as an absolute path, so a
    relative pattern gets ``*`` and a separator in front of it. On Windows,
    a pattern with ``/`` and no ``\\`` gets ``\\`` in place of ``/``.
    ``top`` is the absolute top of the work tree, so a pattern can name a
    folder above it, as in pytest (R4-6).

    >>> _matches(("repo/tests/check_*.py",), "tests/check_a.py", "/home/u/repo")
    True
    >>> _matches(("repo/tests/check_*.py",), "tests/check_a.py", "/home/u/other")
    False
    """
    file = PurePath(top) / PurePosixPath(path)
    for pattern in patterns:
        if sys.platform.startswith("win") and os.sep not in pattern and "/" in pattern:
            pattern = pattern.replace("/", os.sep)
        if os.sep not in pattern:
            name = file.name
        else:
            name = str(file)
            # pytest gives an absolute path. A top with a root and no drive
            # ("/home/u/repo" on Windows) counts as absolute too.
            if file.anchor and not os.path.isabs(pattern):
                pattern = f"*{os.sep}{pattern}"
        if fnmatch.fnmatch(name, pattern):
            return True
    return False


def file_rule(top: Path, tree_hash: str, folder: str) -> FileRule:
    """The test-file patterns of a gate in ``folder`` (from the top), from the config in the tree ``tree_hash``."""
    return _first_rule(lambda directory: folder_config(top, tree_hash, directory), folder, str(Path(top)))


def files_rule(files: Mapping[str, bytes], folder: str, top: str) -> FileRule:
    """``file_rule`` on the files ``files`` (each path from the top, and its content), with no git."""
    return _first_rule(lambda directory: folder_rule(files, directory, top), folder, top)


def _first_rule(config_of: Callable[[str], tuple[str, FileRule] | None], folder: str, top: str) -> FileRule:
    """The rule of the first config from ``folder`` up to the top, as pytest finds its config, or the default."""
    for directory in _folders(folder):
        found = config_of(directory)
        if found is not None:
            return found[1]
    return FileRule(DEFAULT_PATTERNS, "the pytest default", top=top)


def path_rules(top: Path, tree_hash: str, folder: str, path: str) -> list[FileRule]:
    """Ruling 48 (a): the rule of the gate folder, and the rule of each config below it on the way to ``path``.

    pytest takes its config from the folder of its arguments, and a record
    holds no command text, so a file is a test file only when each of these
    rules names it: it fails closed. ``path`` is from the top.
    """
    return _path_rules(lambda directory: folder_config(top, tree_hash, directory), folder, path, str(Path(top)))


def files_path_rules(files: Mapping[str, bytes], folder: str, path: str, top: str) -> list[FileRule]:
    """``path_rules`` on the files ``files`` (each path from the top, and its content), with no git."""
    return _path_rules(lambda directory: folder_rule(files, directory, top), folder, path, top)


def _path_rules(config_of: Callable[[str], tuple[str, FileRule] | None], folder: str, path: str,
                top: str) -> list[FileRule]:
    rules = [_first_rule(config_of, folder, top)]
    base = "" if folder in ("", ".") else f"{folder}/"
    if not path.startswith(base):
        return rules
    parts = PurePosixPath(path[len(base):]).parts[:-1]
    for end in range(1, len(parts) + 1):
        found = config_of(base + "/".join(parts[:end]))
        if found is not None:
            rules.append(found[1])
    return rules


def folder_config(top: Path, tree_hash: str, directory: str) -> tuple[str, FileRule] | None:
    """The pytest config file of ``directory`` itself and its rule, or None when the folder holds no pytest config.

    The file is the first of ``CONFIG_NAMES`` that holds pytest config, as
    pytest reads one folder. A tree hash names its content, so the answer
    for one folder is kept.
    """
    return _folder_config(str(Path(top)), tree_hash, directory)


@functools.lru_cache(maxsize=256)
def _folder_config(top: str, tree_hash: str, directory: str) -> tuple[str, FileRule] | None:
    return folder_rule(TreeFiles(top, tree_hash), directory, top)


class TreeFiles(Mapping):
    """The files of the tree ``tree_hash`` as a mapping from a path to its content. A file is read only when asked.

    R4-6: the one listing of the tree says which config files exist, so no
    git call runs for an absent file, and a file that the listing holds but
    git cannot read stops the check (it never falls back to the default).
    """

    def __init__(self, top: str, tree_hash: str) -> None:
        self.top, self.tree_hash = top, tree_hash
        self.entries = treefiles.tree_entries(Path(top), tree_hash)

    def __contains__(self, path: object) -> bool:
        return path in self.entries

    def __getitem__(self, path: str) -> bytes:
        if path not in self.entries:
            raise KeyError(path)
        data = treefiles.blob_at(Path(self.top), self.tree_hash, path)
        if data is None:
            raise ConfigReadError(f"git cannot read the pytest config {one_line(path)} of the tree "
                                  f"{self.tree_hash[:12]}")
        return data

    def __iter__(self) -> Iterator[str]:
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)


def folder_rule(files: Mapping[str, bytes], directory: str, top: str) -> tuple[str, FileRule] | None:
    """The pytest config file of ``directory`` among ``files`` and its rule, or None. No git.

    ``files`` maps each path from the top to its content; a mapping can
    read a file only when it is asked for one (``TreeFiles``). The file is
    the first of ``CONFIG_NAMES`` in the folder that holds pytest config.
    """
    for name in CONFIG_NAMES:
        path = name if directory == "." else f"{directory}/{name}"
        if path not in files:
            continue
        data = files[path]
        try:
            found = _config(name, data)
            if found is not None:
                values, mode = found
                # pytest: config.getoption("doctestglob") or ["test*.txt"] (_pytest/doctest.py:151 of the pinned 9.0.3),
                # so a glob of addopts takes the place of the default (R4-6: a default beside it was wider than pytest).
                globs = _doctest_globs(values.get("addopts"), mode) or DEFAULT_DOCTEST_GLOBS
                # R5-7, the ruling 41 guard: a glob that names a production probe name names each file, so no test.
                globs = tuple(glob for glob in globs if not names_production(glob, top))
                return path, FileRule(_patterns(values.get("python_files"), mode, top), path, globs, top)
        except (_Unreadable, TypeError, AttributeError, ValueError):
            # A config that pytest refuses, or a value of a type that no rule here expects: fail closed
            # to the default, never "a check of the batch stopped" (R3-6).
            return path, FileRule(DEFAULT_PATTERNS, f"the pytest default, because {path} cannot be read", top=top)
    return None


def _folders(folder: str) -> list[str]:
    """The gate folder and each folder above it, up to the top (".").

    >>> _folders("a/b"), _folders(".")
    (['a/b', 'a', '.'], ['.'])
    """
    parts = [part for part in PurePosixPath(folder or ".").parts if part != "."]
    return ["/".join(parts[:end]) for end in range(len(parts), 0, -1)] + ["."]


def _config(name: str, data: bytes) -> tuple[dict, str] | None:
    """The pytest config of one file and its mode ("ini" or "toml"), or None when the file holds none.

    It follows ``_pytest.config.findpaths.load_config_dict_from_file`` of
    pytest 9. None makes the search read on, as pytest does.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _Unreadable(str(exc)) from None
    if name.endswith(".toml"):
        return _toml_config(name, text)
    try:
        sections = pytest_ini.read_ini(text)
    except pytest_ini.IniError as exc:
        raise _Unreadable(str(exc)) from None
    if name == "setup.cfg":
        if "tool:pytest" in sections:
            return sections["tool:pytest"], "ini"
        if "pytest" in sections:
            raise _Unreadable("pytest refuses a [pytest] section in setup.cfg")
        return None
    if "pytest" in sections:
        return sections["pytest"], "ini"
    return ({}, "ini") if name in ("pytest.ini", ".pytest.ini") else None


def _toml_config(name: str, text: str) -> tuple[dict, str] | None:
    """The pytest config of a TOML file: the ``[pytest]`` table, or ``[tool.pytest]`` of ``pyproject.toml``.

    It mirrors ``load_config_dict_from_file`` of the pinned pytest 9.0.3
    (``_pytest/config/findpaths.py``): line 110 reads ``[pytest]`` of
    ``pytest.toml``; line 122 reads ``tool.pytest`` and line 127 its
    ``ini_options``; line 129 refuses both only when both are not empty
    (``if toml_config and ini_config``); line 144 takes ``ini_options``
    when it is not None, and line 152 reads it as a table. A value that
    those lines cannot read as a table makes pytest stop, so it cannot be
    read here.
    """
    try:
        value = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise _Unreadable(str(exc)) from None
    if name in ("pytest.toml", ".pytest.toml"):
        table = value.get("pytest", {})
        if not isinstance(table, dict):
            raise _Unreadable("pytest is not a table")  # pytest stops on it too
        return dict(table), "toml"
    tool = value.get("tool", {})
    tool = tool.get("pytest", {}) if isinstance(tool, dict) else None
    if not isinstance(tool, dict):
        raise _Unreadable("tool.pytest is not a table")  # pytest stops on it too
    native = {key: item for key, item in tool.items() if key != "ini_options"}
    ini = tool.get("ini_options")
    if native and ini:  # pytest refuses both; an empty [tool.pytest.ini_options] table is not "both"
        raise _Unreadable("pytest refuses [tool.pytest] and [tool.pytest.ini_options] in one file")
    if native:
        return native, "toml"
    if ini is None:
        return None
    if not isinstance(ini, dict):
        raise _Unreadable("tool.pytest.ini_options is not a table")  # pytest stops on it (line 152)
    # pytest gives each value that is not a list as a text in INI mode.
    return {key: item if isinstance(item, list) else str(item) for key, item in ini.items()}, "ini"


def _patterns(value, mode: str, top: str = "/") -> tuple[str, ...]:
    """The test-file patterns of a ``python_files`` value, with each pattern that names production code left out.

    The probe runs under ``top``, the absolute top of the work tree that the
    rule matches in, so a pattern that names production code through a
    folder above the top (``repo/*.py``) is left out too.

    pytest reads python_files with the "args" type: in INI mode a text is
    split with ``shlex.split``, and in TOML mode the value must be a list
    of texts. A value that pytest refuses raises ``_Unreadable``.

    >>> _patterns(None, "ini"), _patterns("tests.py  test_*.py", "ini"), _patterns(["*.py", "check_*.py"], "toml")
    (('test_*.py', '*_test.py'), ('tests.py', 'test_*.py'), ('check_*.py',))
    >>> _patterns("?*.py", "ini"), _patterns("check_*.py # tests.py", "ini")
    ((), ('check_*.py', '#', 'tests.py'))
    """
    if value is None:
        return DEFAULT_PATTERNS
    if isinstance(value, str) and mode == "ini":
        try:
            items = shlex.split(value)
        except ValueError as exc:
            raise _Unreadable(f"python_files cannot be split ({exc})") from None
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        items = value
    else:
        raise _Unreadable(f"python_files is not a list of texts in {mode.upper()} mode")
    return tuple(item for item in items if not names_production(item, top))


def _doctest_globs(value, mode: str) -> tuple[str, ...]:
    """Each ``--doctest-glob`` of an ``addopts`` value ("args" type, as ``_patterns`` reads it).

    >>> _doctest_globs("-q --doctest-glob='*.md' --doctest-glob *.rst", "ini")
    ('*.md', '*.rst')
    """
    if value is None:
        return ()
    if isinstance(value, str) and mode == "ini":
        items = shlex.split(value)
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        items = value
    else:
        raise _Unreadable(f"addopts is not a list of texts in {mode.upper()} mode")
    globs = []
    for index, item in enumerate(items):
        if item.startswith("--doctest-glob="):
            globs.append(item.split("=", 1)[1])
        elif item == "--doctest-glob" and index + 1 < len(items):
            globs.append(items[index + 1])
    return tuple(globs)


def names_production(pattern: str, top: str = "/") -> bool:
    """True when ``pattern`` matches a name of ``PROBE_NAMES`` (in a probe folder, for a pattern with a ``/``).

    The probe folders are under ``top``, the absolute top of the work tree
    that the rule matches in: a pattern with a ``/`` matches the absolute
    path (``_matches``), so the probe must see the same path (the security
    review of 65925fc2).

    >>> [names_production(p) for p in ("*.py", "?*.py", "[!t]*.py", "test_*.py", "tests.py", "*_test.py")]
    [True, True, True, False, False, False]
    >>> names_production("repo/*.py", "/home/u/repo"), names_production("repo/*.py", "/home/u/other")
    (True, False)
    """
    probe = FileRule((pattern,), "probe", top=top)
    return any(probe.is_test_file(folder + name) for folder in _PROBE_FOLDERS for name in PROBE_NAMES)
