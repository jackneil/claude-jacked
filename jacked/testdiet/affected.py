"""The test files that a change touches: ``jacked tests affected``.

The change is every file that differs between the merge base of HEAD and a
base ref and the work tree: commits, changes that are not committed (a
deleted file too) and untracked files that git does not ignore. With no
``--base`` the ref is ``origin/HEAD``, else ``origin/main``, else
``origin/master``; when none exists, the change is the work tree against
HEAD only.

A test file is a file that ``testfiles.file_language`` names, the rule the
suite governor counts with. It is affected when one of these holds, one
level deep (a test of a module that imports a changed module is not listed):

- it is a changed file itself;
- Python: a changed ``conftest.py`` is in its folder or above it;
- Python: it names a changed module as a whole dotted name (``import``,
  ``from ... import``, or a string such as ``"pkg.mod.attr"``), or imports
  it with ``from pkg import mod``. A module of one segment counts only in
  an import statement;
- JavaScript and TypeScript: a quoted specifier ends in ``/<stem>`` or
  ``/<stem>.<ext>`` (``index.*`` is its folder);
- Go: a changed ``.go`` file is in its folder;
- any file: its text holds the path of a changed file, or a suffix of that
  path with at least two segments (``"web" / "page.html"`` joins count).

A changed file that configures the tests or their dependencies
(``pyproject.toml``, a lock file, ``vitest.config.ts``) names no test, so
``config_files`` reports it for the language it configures. When no test file
names the change, ``jacked tests affected -- CMD`` refuses to choose, and so it
does for a selection of half the suite or more.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from jacked import git_guard
from jacked.public_errors import describe
from jacked.testdiet import tree
from jacked.testdiet.model import DEFAULT_BRANCH_REF, git_name
from jacked.testdiet.testfiles import file_language

logger = logging.getLogger(__name__)

#: The default bases, in order: the name in the output and the ref.
DEFAULT_BASES = (("origin/HEAD", DEFAULT_BRANCH_REF), ("origin/main", "refs/remotes/origin/main"),
                 ("origin/master", "refs/remotes/origin/master"))
#: Files that configure the tests or their dependencies, with the language of the tests they configure: no test
#: names them, and any test of that language can depend on them.
_CONFIG_NAMES = {"pytest.ini": "py", "pyproject.toml": "py", "setup.cfg": "py", "setup.py": "py", "tox.ini": "py",
                 "uv.lock": "py", "poetry.lock": "py", "package.json": "js", "tsconfig.json": "js",
                 "package-lock.json": "js", "pnpm-lock.yaml": "js", "yarn.lock": "js", "bun.lock": "js",
                 "bun.lockb": "js", "go.mod": "go", "go.sum": "go", "Cargo.toml": "rust", "Cargo.lock": "rust"}
_CONFIG_RE = ((re.compile(r"(?:vitest|jest|vite|playwright|babel)\.config\.[cm]?[jt]s|\.babelrc"), "js"),
              (re.compile(r"requirements[\w.-]*\.txt"), "py"))
_JS_EXTS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
#: A dotted name that starts a run of name characters and dots (so ``x.pkg.mod`` never gives ``pkg.mod``).
_DOTTED_RE = re.compile(r"(?<![\w.])(?!\d)\w[\w.]*")
_FROM_RE = re.compile(r"^[ \t]*from[ \t]+([\w.]+)[ \t]+import[ \t]*(\([^)]*\)|[^\n#;]*(?:\\\r?\n[^\n#;]*)*)", re.M)
_IMPORT_RE = re.compile(r"^[ \t]*import[ \t]+([^\n#;]*(?:\\\r?\n[^\n#;]*)*)", re.M)
#: The end of one string and the start of the next around a ``/`` (a pathlib join): it becomes one ``/``.
_JOIN_RE = re.compile(r"""["']\s*/\s*[rRbBuU]?["']""")
_PATH_TOKEN_RE = re.compile(r"[\w.\-/+@~]+")
_QUOTED_RE = re.compile(r"""(["'`])([^"'`\n]*/[^"'`\n]*)\1""")


class AffectedError(RuntimeError):
    """The change cannot be read (a ref, a merge base or a git call)."""


@dataclass(frozen=True)
class Selection:
    """The changed files, the affected test files (sorted), a note on the base, the changed configuration
    files, and the count of test files that were judged (the suite of the language)."""

    changed: tuple[str, ...]
    tests: tuple[str, ...]
    note: str | None = None
    config: tuple[str, ...] = ()
    total: int = 0


@dataclass(frozen=True)
class ChangeKeys:
    """What a test file is matched against, built from the changed paths by ``change_keys``."""

    changed: frozenset[str]
    paths: frozenset[str]
    basenames: frozenset[str]
    modules: frozenset[str]
    module_heads: frozenset[str]
    js: frozenset[str]
    go_dirs: frozenset[str]
    conftest_dirs: frozenset[str] = frozenset()


def is_test_name(path: str) -> bool:
    """True when ``path`` is a test file of any language (``testfiles.file_language``).

    >>> [is_test_name(p) for p in ("tests/test_a.py", "web/a.test.mts", "src/__tests__/a.ts", "tests/util.py")]
    [True, True, True, False]
    """
    return file_language(path) is not None


def config_files(changed: Iterable[str], language: str | None = None) -> tuple[str, ...]:
    """The changed files that configure the tests (of ``language``, or of any) or their dependencies, sorted.

    >>> config_files(["pyproject.toml", "web/vitest.config.mts", "jacked/a.py", "requirements-dev.txt"])
    ('pyproject.toml', 'requirements-dev.txt', 'web/vitest.config.mts')
    >>> config_files(["web/package.json", "pyproject.toml"], "py")
    ('pyproject.toml',)
    """
    kinds = {p: _config_language(p.rpartition("/")[2]) for p in changed}
    return tuple(sorted(p for p, kind in kinds.items() if kind and language in (None, kind)))


def _config_language(name: str) -> str | None:
    if name in _CONFIG_NAMES:
        return _CONFIG_NAMES[name]
    return next((kind for pattern, kind in _CONFIG_RE if pattern.fullmatch(name)), None)


def module_names(path: str) -> list[str]:
    """The dotted names of a Python file: the full one, and the one with a leading ``src/`` cut.

    >>> module_names("pkg/sub/mod.py")
    ['pkg.sub.mod']
    >>> module_names("src/pkg/__init__.py")
    ['src.pkg', 'pkg']
    >>> module_names("my-tools/run.py"), module_names("README.md")
    ([], [])
    """
    if not path.endswith(".py"):
        return []
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    found = []
    for chunk in (parts, parts[1:] if parts[:1] == ["src"] else []):
        if chunk and all(part.isidentifier() for part in chunk):
            found.append(".".join(chunk))
    return found


def path_keys(path: str) -> set[str]:
    """The path (with no ``./`` or ``../``) and each of its suffixes of at least two segments.

    >>> sorted(path_keys("data/web/update.html"))
    ['data/web/update.html', 'web/update.html']
    >>> sorted(path_keys("./README.md."))
    ['README.md']
    """
    parts = [part for part in path.rstrip(".").split("/") if part not in ("", ".", "..")]
    if not parts:
        return set()
    return {"/".join(parts[i:]) for i in range(len(parts) - 1)} | {"/".join(parts)}


def _strip_js_ext(name: str) -> str:
    for ext in _JS_EXTS:
        if name.endswith(ext) and len(name) > len(ext):
            return name[:-len(ext)]
    return name


def js_keys(path: str) -> set[str]:
    """The specifier keys of a changed JavaScript or TypeScript file: its stem, or its folder for ``index.*``.

    >>> sorted(js_keys("web/src/api.ts")), sorted(js_keys("web/store/index.js")), js_keys("web/a.css")
    (['api'], ['store', 'store/index'], set())
    """
    folder, _, name = path.rpartition("/")
    stem = _strip_js_ext(name)
    if stem == name:
        return set()
    if stem != "index":
        return {stem}
    parent = folder.rpartition("/")[2]
    return {parent, f"{parent}/index"} if parent else set()


def specifier_keys(spec: str) -> set[str]:
    """The keys of a quoted specifier with a ``/``: its last segment (JS extension cut), alone and with its folder.

    >>> sorted(specifier_keys("../src/api.js")), sorted(specifier_keys("./store")), specifier_keys("react")
    (['api', 'src/api'], ['store'], set())
    """
    parts = [part for part in spec.split("/") if part not in ("", ".", "..")]
    if "/" not in spec or not parts:
        return set()
    last = _strip_js_ext(parts[-1])
    return {last, f"{parts[-2]}/{last}"} if len(parts) > 1 else {last}


def imported_names(text: str) -> set[str]:
    """The dotted names that the import statements of ``text`` load (``from X import a`` gives X and X.a).

    >>> sorted(imported_names("from pkg.sub import (a,\\n    mod as m,  # note\\n)\\nimport x.y as z, w\\n"))
    ['pkg.sub', 'pkg.sub.a', 'pkg.sub.mod', 'w', 'x.y']
    """
    found: set[str] = set()
    for match in _FROM_RE.finditer(text):
        found.add(match.group(1))
        found.update(f"{match.group(1)}.{name}" for name in _import_list(match.group(2)))
    for match in _IMPORT_RE.finditer(text):
        found.update(_import_list(match.group(1)))
    return found


def _import_list(part: str) -> list[str]:
    body = re.sub(r"#[^\n]*", "", part).replace("\\", " ").strip().strip("()")
    names = (item.split() for item in body.split(","))
    return [words[0] for words in names if words and words[0] != "*"]


def change_keys(changed: Iterable[str]) -> ChangeKeys:
    """Build the keys of each rule from the changed paths."""
    changed = frozenset(changed)
    paths = {key for path in changed for key in path_keys(path)}
    modules = {name for path in changed for name in module_names(path)}
    js = {key for path in changed for key in js_keys(path)}
    return ChangeKeys(
        changed=changed, paths=frozenset(paths), basenames=frozenset(key.rpartition("/")[2] for key in paths),
        modules=frozenset(modules), module_heads=frozenset(name.split(".")[0] for name in modules),
        js=frozenset(js), go_dirs=frozenset(path.rpartition("/")[0] for path in changed if path.endswith(".go")),
        conftest_dirs=frozenset(path.rpartition("/")[0] for path in changed
                                if path.rpartition("/")[2] == "conftest.py"))


def is_affected(path: str, text: str, keys: ChangeKeys) -> bool:
    """True when the test file ``path`` with the content ``text`` is affected by the change of ``keys``.

    >>> keys = change_keys(["web/src/api.ts", "cmd/srv/main.go", "pkg/sub/mod.py", "data/web/page.html"])
    >>> is_affected("web/test/api.test.ts", "import {x} from '../src/api.js'", keys)
    True
    >>> is_affected("cmd/srv/main_test.go", "", keys), is_affected("cmd/x_test.go", "", keys)
    (True, False)
    >>> is_affected("tests/test_m.py", "import pkg.sub.module", keys)
    False
    >>> is_affected("tests/test_m.py", 'patch("pkg.sub.mod.clock")', keys)
    True
    >>> is_affected("tests/test_p.py", 'ROOT / "web" / "page.html"', keys)
    True
    >>> is_affected("tests/unit/test_q.py", "", change_keys(["tests/conftest.py"]))
    True
    """
    if path in keys.changed:
        return True
    if path.endswith(".py") and any(d == "" or path.startswith(f"{d}/") for d in keys.conftest_dirs):
        return True
    if path.endswith("_test.go") and path.rpartition("/")[0] in keys.go_dirs:
        return True
    if path.endswith(".py") and keys.modules and _python_hit(text, keys):
        return True
    if path.endswith(_JS_EXTS) and keys.js and _js_hit(text, keys.js):
        return True
    return bool(keys.paths) and _path_hit(text, keys)


def _python_hit(text: str, keys: ChangeKeys) -> bool:
    for token in _DOTTED_RE.findall(text):
        parts = token.split(".")
        if parts[0] in keys.module_heads and any(
                ".".join(parts[:i]) in keys.modules for i in range(2, len(parts) + 1)):
            return True
    for name in imported_names(text):
        parts = name.split(".")
        if any(".".join(parts[:i]) in keys.modules for i in range(1, len(parts) + 1)):
            return True
    return False


def _js_hit(text: str, js: frozenset[str]) -> bool:
    return any(not specifier_keys(match.group(2)).isdisjoint(js) for match in _QUOTED_RE.finditer(text))


def _path_hit(text: str, keys: ChangeKeys) -> bool:
    for token in _PATH_TOKEN_RE.findall(_JOIN_RE.sub("/", text)):
        token = token.rstrip(".")
        if token.rpartition("/")[2] in keys.basenames and not path_keys(token).isdisjoint(keys.paths):
            return True
    return False


# Git --------------------------------------------------------------------

def base_commit(top: Path, base: str | None) -> tuple[str, str | None]:
    """The commit to compare with, and a note when the default base is missing and HEAD is used instead.

    An explicit ``base`` that is not a commit, or that has no merge base with
    HEAD, raises ``AffectedError``: a typo must not shrink the list.
    """
    head = tree.rev(top, "HEAD^{commit}")
    if head is None:
        raise AffectedError("the current branch has no commit, so every test file is new: run every test")
    # A clone made before its remote had a default branch has no origin/HEAD: try the usual names.
    candidates = [(base, base)] if base is not None else list(DEFAULT_BASES)
    found = next(((name, tip) for name, tip in ((n, tree.rev(top, f"{ref}^{{commit}}")) for n, ref in candidates)
                  if tip), None)
    if found is None:
        if base is not None:
            raise AffectedError(f"the base {base!r} is not a commit of this repository")
        return head, ("none of origin/HEAD, origin/main and origin/master exists, so only the changes since HEAD "
                      "count (not committed and untracked). Give --base REF to count the commits of a branch.")
    name, tip = found
    code, out = tree.git(top, "merge-base", "--end-of-options", "HEAD", tip)
    lines = tree.output_lines(out)
    if code == 0 and len(lines) == 1:
        return lines[0], None
    if base is not None:
        raise AffectedError(f"HEAD and {base!r} have no merge base. Give a --base that shares history with HEAD.")
    return head, f"HEAD and {name} have no merge base, so only the changes since HEAD count."


def _names(top: Path, *args: str, env: dict[str, str] | None = None) -> list[str]:
    code, out = tree.git(top, *args, env=env)
    if code != 0:
        raise AffectedError(f"git {args[0]} exited with {code}")
    return [git_name(name).rstrip("/") for name in out.split(b"\0") if name]


def changed_files(top: Path, base: str | None) -> tuple[list[str], list[str], str | None]:
    """The changed paths (sorted), the untracked paths, and the note of ``base_commit``.

    The diff runs with every filter driver of the repository off (as ``loss``
    reads the work tree), so a read runs no program of the repository config.
    """
    commit, note = base_commit(top, base)
    env = git_guard.guarded_git_env(tree.git_program() or "git", str(top))
    if env is None:
        raise AffectedError("git cannot list the filter drivers of this repository, so the work tree is not read")
    diffed = _names(top, "diff", "--name-only", "-z", "--no-renames", "--no-relative", "--no-color",
                    "--no-ext-diff", "--no-textconv", commit, "--", env=env)
    untracked = _names(top, "ls-files", "-z", "--others", "--exclude-standard")
    return sorted(set(diffed) | set(untracked)), untracked, note


def _read(top: Path, path: str) -> str | None:
    try:
        return (top / path).read_bytes().decode("utf-8", "replace")
    except OSError as exc:
        logger.debug("affected: a test file cannot be read (%s)", describe(exc))
        return None


def select(cwd: Path, base: str | None = None, language: str | None = None) -> Selection:
    """The changed files and the affected test files of the work tree that holds ``cwd``.

    Paths are relative to the top of the work tree, with ``/``. ``language``
    ("py", "js", "go") keeps the test files of one runner's language. A test
    file that cannot be read counts as affected. Outside a work tree this
    raises ``tree.NotAWorkTree``; a ref or a git call that fails raises
    ``AffectedError``.
    """
    top = tree.work_tree_top(cwd)
    changed, untracked, note = changed_files(top, base)
    keys = change_keys(changed)
    tracked = _names(top, "ls-files", "-z", "--cached")
    tests, total = [], 0
    for path in sorted({p for p in (*tracked, *untracked) if is_test_name(p)}):
        if (language and file_language(path) != language) or not (top / path).is_file():
            continue
        total += 1
        text = "" if path in keys.changed else _read(top, path)
        if text is None or is_affected(path, text, keys):
            tests.append(path)
    return Selection(changed=tuple(changed), tests=tuple(tests), note=note, config=config_files(changed, language),
                     total=total)


def refusal(found: Selection) -> str | None:
    """Why ``affected -- CMD`` does not choose: no base, a changed test configuration that no test names, or at
    least half the suite.

    >>> refusal(Selection(changed=("a.py",), tests=("t/test_a.py",), total=40)) is None
    True
    >>> refusal(Selection(changed=("uv.lock",), tests=(), config=("uv.lock",)))[:38]
    'a test configuration changed (uv.lock)'
    >>> refusal(Selection(changed=("uv.lock", "a.py"), tests=("t/test_a.py",), config=("uv.lock",))) is None
    True
    >>> refusal(Selection(changed=("a.py",), tests=tuple(f"t/test_{i}.py" for i in range(20)), total=30))[:34]
    '20 of 30 test files are affected, '
    """
    from jacked.testdiet.suite_size import MIN_FILES

    by_name = " Run the test files of your change by name."
    if found.note:
        return f"{found.note} affected does not choose without a base.{by_name}"
    if found.config and not found.tests:
        return (f"a test configuration changed ({_shown(found.config)}) and no test file names the change: every "
                f"test can depend on it, so the main session runs the whole suite.{by_name}")
    if found.total >= MIN_FILES and len(found.tests) * 2 >= found.total:
        return (f"{len(found.tests)} of {found.total} test files are affected, at least half the suite, which the "
                f"main session runs once, at the end.{by_name} If the change needs the whole suite, say so in your "
                "reply to the main session.")
    return None


def config_warning(found: Selection) -> str | None:
    """The line for a changed test configuration when affected still chooses: some test names the change.

    >>> config_warning(Selection(changed=("uv.lock", "a.py"), tests=("t/test_a.py",), config=("uv.lock",)))[:38]
    'a test configuration changed (uv.lock)'
    """
    if not found.config or not found.tests:
        return None
    return (f"a test configuration changed ({_shown(found.config)}): these tests cover the code of the change, and "
            "the main session's full gate covers the configuration")


def _shown(paths: tuple[str, ...]) -> str:
    return ", ".join(paths[:3]) + (", ..." if len(paths) > 3 else "")


def summary(found: Selection, *, command: bool) -> str:
    """The one stderr line: the counts, and why nothing runs when no test file is affected.

    >>> summary(Selection(changed=("a.py",), tests=()), command=True)
    '1 changed file, 0 affected test files: no test file imports or reads a changed file, so the command does not run'
    >>> summary(Selection(changed=("a.py", "b.py"), tests=("t/test_a.py",)), command=False)
    '2 changed files, 1 affected test file'
    """
    count, hits = len(found.changed), len(found.tests)
    line = (f"{count} changed file{'' if count == 1 else 's'}, "
            f"{hits} affected test file{'' if hits == 1 else 's'}")
    if hits:
        return line
    line += ": no test file imports or reads a changed file"
    return line + (", so the command does not run" if command else "")
