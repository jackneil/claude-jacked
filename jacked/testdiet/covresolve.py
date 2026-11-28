r"""The file names of a Cobertura file as paths of a tree, and the root of each side of ``covdiff``.

A Cobertura file names each file through its ``source`` elements. coverage.py
writes the absolute folder where it ran (``--cov=.``) or a folder below it
(``--cov=src``). So the root of the work tree on the machine that wrote the
file is the given root (``--before-report-root`` or ``--after-report-root``),
or the top of this work tree, or one folder of the path of a source that
gives files of the tree. Only one such folder may give files: two give a
refusal, and a count of files never decides. A side that resolves no file of
its tree is refused, because a comparison with an empty side finds no lost
line and proves nothing. All the rules are pure: no git and no file.
"""

from __future__ import annotations

import ntpath
import posixpath
import re
from collections.abc import Container, Iterable
from dataclasses import dataclass

from pathlib import Path

from jacked.testdiet.model import one_line
from jacked.testdiet.treelookup import relative_path

#: The root of ``relative_path`` for a relative name: the rule reads no root for it.
_NO_ROOT = Path("/")


class CoverageError(ValueError):
    """A Cobertura file or a commit of ``covdiff`` cannot be used. The message is one line."""


@dataclass(frozen=True)
class Cobertura:
    """What the reader keeps of one Cobertura file: its sources, the covered lines of each file name, its SHA-256.

    ``covered`` maps each ``filename`` of a ``class`` element, as the file
    writes it, to the numbers of its lines with one hit or more.
    """

    sources: tuple[str, ...]
    covered: dict[str, frozenset[int]]
    sha256: str


@dataclass(frozen=True)
class Resolved:
    """One side with its files resolved: the covered lines of each path from the top, and the names that no path holds.

    ``not_read`` maps a file name, as the ledger keeps it (``shown_name``),
    to the reason: ``two-files`` (two sources give two files of the tree)
    or ``not-in-tree`` (no source gives a file of the tree).
    """

    lines: dict[str, frozenset[int]]
    not_read: dict[str, str]


@dataclass(frozen=True)
class RootChoice:
    """The roots of one side: ``side`` is ``before`` or ``after``; ``given`` is True when its flag gave ``roots``."""

    side: str
    roots: tuple[str, ...]
    given: bool


def absolute(path: str) -> str | None:
    r"""``path`` with ``/`` separators when it is absolute (POSIX, a Windows drive or a share), else None.

    >>> absolute("/ci/app"), absolute("C:\\a\\repo"), absolute("\\\\host\\share\\x"), absolute("src")
    ('/ci/app', 'C:/a/repo', '//host/share/x', None)
    """
    if posixpath.isabs(path):
        return path
    if ntpath.isabs(path) or re.match(r"[A-Za-z]:[\\/]", path):
        return path.replace("\\", "/")
    return None


def _below(path: str, roots: Iterable[str]) -> str | None:
    """The part of the absolute ``path`` below one of ``roots``, as a path from the top, or None."""
    for root in roots:
        root = (absolute(root) or root).rstrip("/") or "/"
        prefix = root if root.endswith("/") else root + "/"
        if path == root:
            return "."
        if path.startswith(prefix):
            return path[len(prefix):]
    return None


def _inside(path: str) -> str | None:
    """``path`` as a normal path from the top, or None when it leaves the top or is absolute."""
    if "\\" in path or absolute(path) is not None or re.match(r"[A-Za-z]:", path):
        return None
    path = posixpath.normpath(path)
    return None if path == ".." or path.startswith("../") else path


def shown_name(name: str, below: str | None) -> str:
    r"""The name of a file of a Cobertura file as the ledger keeps it: a normal path inside the top, or the last part.

    The ledger is a tracked file, so a path of another machine (a home
    folder, a Windows drive, a share, a name that climbs out of the top)
    never goes into it: only its last part does. ``below`` is the part of
    an absolute name below the root: it is normalized before the check
    too, so ``..`` and ``//`` after the root cannot pass. The check is the
    path rule of the ledger (``treelookup.relative_path``), so each name
    passes ``ledger verify``: a ``%`` and a ``:`` of the last part are
    percent-escaped.

    >>> shown_name("src/./a.py", None), shown_name("C:\\Users\\u\\b.py", None), shown_name("../../home/u/c.py", None)
    ('src/a.py', 'b.py', 'c.py')
    >>> shown_name("/w/../../u/d.py", "../../u/d.py"), shown_name("/w//home/u/e.py", "/home/u/e.py")
    ('d.py', 'e.py')
    >>> shown_name("src/a:b.py", None), shown_name("webpack:///./src/a.ts", None), shown_name("C:foo.py", None)
    ('a%3Ab.py', 'a.ts', 'C%3Afoo.py')
    """
    inside = _inside(name if below is None else below)
    if inside is not None and relative_path(inside, root=_NO_ROOT) == inside:
        return inside
    last = re.split(r"[\\/]", name.rstrip("/\\"))[-1]
    last = last.replace("%", "%25").replace(":", "%3A")  # a ":" part is no path of the ledger (a Windows drive)
    return last if last not in ("", ".", "..") else "unnamed"


def resolve_cobertura(cob: Cobertura, holds: Container[str], root: str | tuple[str, ...]) -> Resolved:
    """Resolve each file name of ``cob`` through each of its sources to a path of the tree whose files are ``holds``.

    ``root`` is the absolute folder of the work tree on the machine that
    wrote the file (one value or several). An absolute source below it
    gives a folder from the top; a relative source is a folder from the
    top; with no source, a name is a path from the top. A name that gives
    one path of the tree takes the covered lines of that path. A name that
    gives two paths, or none, is in ``not_read`` with its reason, by the
    name that ``shown_name`` gives.

    >>> cob = Cobertura(("/ci/app/src", "/ci/app/lib"), {"a.py": frozenset({3}), "b.py": frozenset({1})}, "")
    >>> found = resolve_cobertura(cob, {"src/a.py", "src/b.py", "lib/b.py"}, "/ci/app")
    >>> found.lines, found.not_read
    ({'src/a.py': frozenset({3})}, {'b.py': 'two-files'})
    """
    roots = (root,) if isinstance(root, str) else tuple(root)
    folders = []
    for source in cob.sources:
        whole = absolute(source)
        folders.append(_inside(source) if whole is None else _below(whole, roots))
    folders = [folder for folder in folders if folder is not None] if cob.sources else ["."]
    lines: dict[str, frozenset[int]] = {}
    not_read: dict[str, str] = {}
    for name, covered in sorted(cob.covered.items()):
        whole = absolute(name)
        below = None if whole is None else _below(whole, roots)
        if whole is not None:
            candidates = [] if below is None else [_inside(below)]
        else:
            candidates = [_inside(posixpath.join(folder, name)) for folder in folders]
        found = {path for path in candidates if path is not None and path in holds}
        if len(found) == 1:
            path = found.pop()
            lines[path] = lines.get(path, frozenset()) | covered
        else:
            not_read[shown_name(name, below)] = "two-files" if found else "not-in-tree"
    return Resolved(lines=lines, not_read=not_read)


def _folders_above(path: str) -> list[str]:
    """``path`` and each folder above it, the deepest first. ``path`` has ``/`` separators."""
    parts = path.rstrip("/").split("/")
    found = ["/".join(parts[:end]) for end in range(len(parts), 0, -1)]
    return [folder or "/" for folder in found if folder or path.startswith("/")]


def _candidate_roots(cob: Cobertura, roots: tuple[str, ...]) -> list[str]:
    """Each folder that can be the root of ``cob``: a folder of the path of each absolute source outside ``roots``.

    With no source, the folders above the common folder of the absolute file names give the candidates.
    """
    paths = [whole for whole in map(absolute, cob.sources) if whole is not None and _below(whole, roots) is None]
    if not cob.sources:
        names = [whole.rsplit("/", 1)[0] for whole in map(absolute, cob.covered) if whole is not None
                 and _below(whole, roots) is None]
        if names:
            try:
                paths.append(posixpath.commonpath(names))
            except ValueError:  # a POSIX name and a Windows name: the first name gives the folders
                paths.append(names[0])
    return list(dict.fromkeys(folder for path in paths for folder in _folders_above(path)))


def resolve_side(cob: Cobertura, holds: Container[str], choice: RootChoice) -> Resolved:
    """One side of ``covdiff``, resolved with its roots, or with the one folder of its sources that gives files.

    A given root that gives no file, a side whose sources give no file
    from any root, two folders that each give files, and a file that
    names no file each raise ``CoverageError`` with one line that names
    the flag of the side.
    """
    flag = f"--{choice.side}-report-root"
    if not cob.covered:
        raise CoverageError(f"the {choice.side} Cobertura file names no file: give the coverage of a run of the gate")
    found = resolve_cobertura(cob, holds, choice.roots)
    if found.lines:
        return found
    if choice.given:
        raise CoverageError(f"the {choice.side} Cobertura file resolves no file of the tree below {flag} "
                            f"{one_line(choice.roots[0])}: give the root of the work tree that wrote it")
    hits = [tried for tried in (resolve_cobertura(cob, holds, root) for root in _candidate_roots(cob, choice.roots))
            if tried.lines]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise CoverageError(f"the {choice.side} Cobertura file resolves files of the tree from {len(hits)} folders of "
                            f"its sources: give {flag} with the root of the work tree that wrote it")
    raise CoverageError(f"the {choice.side} Cobertura file resolves no file of the tree: no folder of its sources is "
                        f"the root of a work tree of this tree. Give {flag} with the root of the work tree that "
                        "wrote it")
