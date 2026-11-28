"""The coverage comparison of a test diet run: the Cobertura reader, the lost-lines rule and ``jacked tests covdiff``.

``covdiff`` reads two Cobertura files: the before file is of the base tree,
and the after file is of the after tree of the last batch. It compares only
the files whose blob is the same in the two trees, and it writes the
coverage block into the ledger::

    {"before": {"xml_sha256", "tree"}, "after": {"xml_sha256", "tree"},
     "lost": [{"file", "lines"}], "not_compared": [{"file", "reason"}]}

A lost line is a line of a production file that a test ran before the
batches and that no test runs after them. A file that holds a test of the
baseline is not compared: its own lines are test code. A file that the
branch changed is not compared, because a line number of one body means
nothing in another body. The rules are pure functions (``compare``,
``resolve_cobertura``); ``coverage_block`` and ``covdiff_command`` are the
thin shell that reads git and the ledger.
"""

from __future__ import annotations

import hashlib
import ntpath
import os
import posixpath
import re
import xml.parsers.expat
from collections.abc import Container
from dataclasses import dataclass
from pathlib import Path

import click

from jacked.regular_file import open_regular_fd
from jacked.testdiet import junit, privacy, store, tree, treefiles
from jacked.testdiet.baseline import load_baseline
from jacked.testdiet.ledger import parse_batches, print_problems, save_ledger
from jacked.testdiet.ledger_command import open_run_ledger
from jacked.testdiet.ledger_model import (
    LedgerError,
    LedgerPlace,
    MissingObject,
    Problem,
    baseline_files,
    is_hex,
    outside_paths,
    private_fields,
)
from jacked.testdiet.model import JUnitError, error_text, one_line

_BLOCK = 1 << 16


class CoverageError(ValueError):
    """A Cobertura file or a commit of ``covdiff`` cannot be used. The message is one line."""


@dataclass(frozen=True)
class CoverageSide:
    """One side of ``covdiff``: the Cobertura file, the commit that it covers, and the root of its machine.

    ``report_root`` is the absolute folder of the work tree on the machine
    that wrote the file (a hosted runner, for example). With no value, the
    top of this work tree is the root.
    """

    xml: Path
    commit: str
    report_root: str | None = None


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

    ``not_read`` maps a file name, as the Cobertura file writes it, to the
    reason: ``two-files`` (two sources give two files of the tree) or
    ``not-in-tree`` (no source gives a file of the tree).
    """

    lines: dict[str, frozenset[int]]
    not_read: dict[str, str]


class _Reader:
    """The expat handlers of one Cobertura file. It keeps the text of ``source`` elements only."""

    def __init__(self) -> None:
        self.root: str | None = None
        self.sources: list[str] = []
        self.covered: dict[str, set[int]] = {}
        self._file: str | None = None
        self._source: list[str] | None = None

    def start(self, name: str, attrs: dict[str, str]) -> None:
        if self.root is None:
            self.root = name
            if name != "coverage":
                raise CoverageError("the root element is not coverage")
        if name == "source":
            self._source = []
        elif name == "class":
            self._file = attrs.get("filename") or None
            if self._file is not None:
                self.covered.setdefault(self._file, set())
        elif name == "line" and self._file is not None:
            number, hits = _number(attrs.get("number")), _number(attrs.get("hits"))
            if number is None or number < 1 or hits is None:
                raise CoverageError("a line element has no line number and hit count")
            if hits > 0:
                self.covered[self._file].add(number)

    def end(self, name: str) -> None:
        if name == "source" and self._source is not None:
            self.sources.append("".join(self._source).strip())
            self._source = None
        elif name == "class":
            self._file = None

    def text(self, data: str) -> None:
        if self._source is not None:
            self._source.append(data)


def _number(value: str | None) -> int | None:
    """The whole number of an attribute, or None. A hit count can be large; a sign or a fraction is not a count."""
    return int(value) if isinstance(value, str) and value.strip().isdigit() else None


def _refuse(what: str):
    def handler(*_args) -> None:
        raise CoverageError(what)
    return handler


def _doctype(_name, _system_id, _public_id, has_internal_subset) -> None:
    # A DOCTYPE with a system ID is read and never loaded (Istanbul and gocover-cobertura write one).
    if has_internal_subset:
        raise CoverageError("the file has a DOCTYPE with an internal subset; a Cobertura file must not have one")


def parse_cobertura(path: Path) -> Cobertura:
    """Read the Cobertura file ``path`` with one streaming expat parser, and hash the bytes that it reads.

    A DOCTYPE with a system ID is read, and its DTD is never loaded. An
    internal subset (``[]`` too), an entity declaration and a reference to
    an undefined entity each raise ``CoverageError``, as does an expat with
    no limit on entity expansion (``junit.check_expat``) and a file that is
    not complete XML. The file must be a regular file.
    """
    try:
        junit.check_expat()
    except JUnitError as exc:
        raise CoverageError(str(exc)) from None
    reader = _Reader()
    parser = xml.parsers.expat.ParserCreate()
    parser.SetParamEntityParsing(xml.parsers.expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartElementHandler, parser.EndElementHandler = reader.start, reader.end
    parser.CharacterDataHandler = reader.text
    parser.StartDoctypeDeclHandler = _doctype
    parser.EntityDeclHandler = _refuse("the file declares an entity; a Cobertura file must not")
    parser.SkippedEntityHandler = _refuse("the file refers to an entity that it does not declare")
    parser.NotationDeclHandler = _refuse("the file declares a notation; a Cobertura file must not")
    name = Path(path).name
    try:
        fd = open_regular_fd(path)
    except OSError as exc:
        raise CoverageError(f"cannot open {name}: {exc.strerror or exc}") from None
    digest = hashlib.sha256()
    try:
        while block := os.read(fd, _BLOCK):
            digest.update(block)
            parser.Parse(block, False)
        parser.Parse(b"", True)
    except xml.parsers.expat.ExpatError as exc:
        raise CoverageError(f"{name} is not complete XML: {exc}") from None
    finally:
        os.close(fd)
    if reader.root is None:
        raise CoverageError(f"{name} has no element")
    return Cobertura(sources=tuple(reader.sources), sha256=digest.hexdigest(),
                     covered={file: frozenset(lines) for file, lines in reader.covered.items()})


def _below(path: str, roots: tuple[str, ...]) -> str | None:
    """The part of the absolute ``path`` below one of ``roots``, as a path from the top, or None."""
    for root in roots:
        root = root.rstrip("/") or "/"
        if path == root:
            return "."
        if path.startswith(root + "/"):
            return path[len(root) + 1:]
    return None


def _inside(path: str) -> str | None:
    """``path`` as a normal path from the top, or None when it leaves the top."""
    path = posixpath.normpath(path)
    return None if path == ".." or path.startswith("../") or posixpath.isabs(path) else path


def _shown(name: str, below: str | None) -> str:
    r"""The name of a file of a Cobertura file as the ledger keeps it: a normal path inside the top, or the last part.

    The ledger is a tracked file, so a path of another machine (a home
    folder, a Windows drive, a share, a name that climbs out of the top)
    never goes into it: only its last part does.

    >>> _shown("src/./a.py", None), _shown("C:\\Users\\u\\b.py", None), _shown("../../home/u/c.py", None)
    ('src/a.py', 'b.py', 'c.py')
    """
    if below is not None:
        return below
    if "\\" not in name and not posixpath.isabs(name) and not ntpath.isabs(name):
        inside = _inside(name)
        if inside is not None:
            return inside
    return re.split(r"[\\/]", name.rstrip("/\\"))[-1] or "unnamed"


def resolve_cobertura(cob: Cobertura, holds: Container[str], root: str | tuple[str, ...]) -> Resolved:
    """Resolve each file name of ``cob`` through each of its sources to a path of the tree whose files are ``holds``.

    ``root`` is the absolute folder of the work tree on the machine that
    wrote the file (one value or several). An absolute source below it
    gives a folder from the top; a relative source is a folder from the
    top; with no source, a name is a path from the top. A name that gives
    one path of the tree takes the covered lines of that path. A name that
    gives two paths, or none, is in ``not_read`` with its reason, by the
    name that ``_shown`` gives.

    >>> cob = Cobertura(("/ci/app/src", "/ci/app/lib"), {"a.py": frozenset({3}), "b.py": frozenset({1})}, "")
    >>> found = resolve_cobertura(cob, {"src/a.py", "src/b.py", "lib/b.py"}, "/ci/app")
    >>> found.lines, found.not_read
    ({'src/a.py': frozenset({3})}, {'b.py': 'two-files'})
    """
    roots = (root,) if isinstance(root, str) else tuple(root)
    folders = [_below(source, roots) if posixpath.isabs(source) else _inside(source) for source in cob.sources]
    folders = [folder for folder in folders if folder is not None] if cob.sources else ["."]
    lines: dict[str, frozenset[int]] = {}
    not_read: dict[str, str] = {}
    for name, covered in sorted(cob.covered.items()):
        below = _below(name, roots) if posixpath.isabs(name) else None
        if posixpath.isabs(name):
            candidates = [] if below is None else [_inside(below)]
        else:
            candidates = [_inside(posixpath.join(folder, name)) for folder in folders]
        shown = _shown(name, below)
        found = {path for path in candidates if path is not None and path in holds}
        if len(found) == 1:
            path = found.pop()
            lines[path] = lines.get(path, frozenset()) | covered
        else:
            not_read[shown] = "two-files" if found else "not-in-tree"
    return Resolved(lines=lines, not_read=not_read)


def compare(before: Resolved, after: Resolved, changed: frozenset[str],
            test_files: frozenset[str]) -> tuple[list[dict], list[dict]]:
    """The lost lines and the files that are not compared, from two resolved sides.

    A file that holds a test (``test_files``) is left out: its lines are
    test code. A file in ``changed`` is not compared. Each other file loses
    each line that it covered before and does not cover after; a file that
    the after side does not hold covers no line. A name of ``not_read`` on
    either side is not compared, with its reason.

    >>> a = Resolved({"src/a.py": frozenset({1, 2}), "src/b.py": frozenset({5})}, {})
    >>> compare(a, Resolved({"src/a.py": frozenset({1})}, {}), frozenset({"src/b.py"}), frozenset())
    ([{'file': 'src/a.py', 'lines': [2]}], [{'file': 'src/b.py', 'reason': 'changed'}])
    """
    not_compared = {**after.not_read, **before.not_read}
    lost = []
    for path in sorted(set(before.lines) | set(after.lines)):
        if path in test_files:
            continue
        if path in changed:
            not_compared.setdefault(path, "changed")
            continue
        gone = before.lines.get(path, frozenset()) - after.lines.get(path, frozenset())
        if gone:
            lost.append({"file": path, "lines": sorted(gone)})
    return lost, [{"file": name, "reason": reason} for name, reason in sorted(not_compared.items())]


def _tree_of(top: Path, commit: str, side: str) -> str:
    found = tree.rev(top, f"{commit}^{{tree}}") if commit else None
    if found is None:
        raise CoverageError(f"the {side} commit {one_line(commit)} is not a commit of this repository")
    return found


def _roots(side: CoverageSide, top: Path) -> tuple[str, ...]:
    if side.report_root:
        return (side.report_root,)
    return tuple(dict.fromkeys((os.path.abspath(top), os.path.realpath(top))))


def coverage_block(before: CoverageSide, after: CoverageSide, place: LedgerPlace, tests: frozenset[str]) -> dict:
    """The coverage block of the two sides: the SHA-256 and the tree of each, the lost lines, the files not compared.

    ``tests`` holds the paths from the top of the files that hold a test of
    the baseline (``ledger_model.baseline_files``). The changed files are
    the paths that differ between the two trees. A commit that is not in
    the repository, and a file that cannot be read, raise ``CoverageError``.
    """
    top = Path(place.top)
    trees = (_tree_of(top, before.commit, "before"), _tree_of(top, after.commit, "after"))
    reads = (parse_cobertura(before.xml), parse_cobertura(after.xml))
    sides = [resolve_cobertura(read, treefiles.tree_paths(top, tree_hash), _roots(side, top))
             for read, tree_hash, side in zip(reads, trees, (before, after))]
    changed = frozenset(outside_paths(top, None, trees[0], trees[1]))
    lost, not_compared = compare(sides[0], sides[1], changed, tests)
    return {"before": {"xml_sha256": reads[0].sha256, "tree": trees[0]},
            "after": {"xml_sha256": reads[1].sha256, "tree": trees[1]},
            "lost": lost, "not_compared": not_compared}


@dataclass(frozen=True)
class CovdiffOptions:
    """The options of ``jacked tests covdiff``: the two sides and the ledger file of the run."""

    before: CoverageSide
    after: CoverageSide
    ledger: Path


def _count(number: int, word: str) -> str:
    return f"{number} {word}" + ("" if number == 1 else "s")


def chain_problems(ledger: dict, place: LedgerPlace, folder: str, options: CovdiffOptions) -> list[str]:
    """The lines that refuse the two commits: the before must match base_tree, the after the last batch.

    Each match is modulo the run files of ``folder`` (``outside_paths``).
    """
    base = ledger.get("base_tree")
    if not is_hex(base):
        return ["the field base_tree is not a tree hash"]
    entries, problems = parse_batches(ledger.get("batches") or {})
    if problems:
        return problems
    final, name = (entries[max(entries)]["after"], f"the after tree of batch {max(entries)}") if entries \
        else (base, "base_tree")
    top = Path(place.top)
    found = []
    for side, expected, what in ((options.before, base, "base_tree"), (options.after, final, name)):
        which = "before" if side is options.before else "after"
        diff = outside_paths(top, folder, expected, _tree_of(top, side.commit, which))
        if diff:
            found.append(f"the {which} commit does not match {what} outside the run files: "
                         f"{_count(len(diff), 'path')}, such as {one_line(diff[0])}")
    return found


def covdiff_command(options: CovdiffOptions) -> int:
    """``jacked tests covdiff``: write the coverage block into the ledger of the run. Exit 0, or 1 after its lines."""
    opened = open_run_ledger(options.ledger, "covdiff writes the coverage block into the ledger")
    if opened is None:
        return 1
    value, place, folder = opened
    try:
        problems = chain_problems(value, place, folder, options)
        if not problems:
            base, why = load_baseline(place.store, value, store.read_runs(place.store))
            problems = [why] if base is None else []
        if problems:
            print_problems([Problem(None, line) for line in problems])
            return 1
        tests = frozenset(baseline_files(place.top, value["base_tree"], base).values())
        block = coverage_block(options.before, options.after, place, tests)
        if private_fields(block, privacy.check_values(True)):
            print_problems([Problem(None, "the coverage block holds a private value of this machine (a file name of a "
                                          "Cobertura file); nothing is written")])
            return 1
        value["coverage"] = block
        save_ledger(place.top, (*folder.split("/"), "ledger.json"), value)
    except MissingObject:
        print_problems([Problem(None, f"a tree of the chain {treefiles.NOT_IN_CLONE}")])
        return 1
    except CoverageError as exc:
        print_problems([Problem(None, str(exc))])
        return 1
    except (LedgerError, tree.TreeError, OSError) as exc:
        print_problems([Problem(None, error_text(exc))])
        return 1
    files = len(block["lost"])
    lines = sum(len(entry["lines"]) for entry in block["lost"])
    click.echo(f"coverage: {_count(lines, 'lost line')} in {_count(files, 'file')}, "
               f"{_count(len(block['not_compared']), 'file')} not compared")
    return 0
