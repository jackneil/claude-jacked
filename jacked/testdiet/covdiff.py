"""The coverage comparison of a test diet run: the Cobertura reader, the lost-lines rule and ``jacked tests covdiff``.

``covdiff`` reads two Cobertura files: the before file is of the base tree,
and the after file is of the after tree of the last batch. It compares only
the files whose blob is the same in the two trees, and it writes the
coverage block into the ledger::

    {"before": {"xml_sha256", "tree"}, "after": {"xml_sha256", "tree"},
     "lost": [{"file", "lines"}], "not_compared": [{"file", "reason"}]}

A lost line is a line of a production file that a test ran before the
batches and that no test runs after them. A test file of the baseline is
left out: its own lines are test code. A production file with an
in-source test, and a file that the branch changed, are listed as not
compared, because a line number of one body means nothing in another
body. The rules are pure functions (``compare``, ``left_out`` and the
rules of ``covresolve``); ``coverage_block`` and ``covdiff_command`` are
the thin shell that reads git and the ledger.
"""

from __future__ import annotations

import hashlib
import os
import xml.parsers.expat
from collections.abc import Container, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import click

from jacked.regular_file import open_regular_fd
from jacked.testdiet import junit, privacy, store, tree, treefiles
from jacked.testdiet.baseline import Baseline, load_baseline
from jacked.testdiet.covresolve import Cobertura, CoverageError, Resolved, RootChoice, resolve_cobertura, resolve_side
from jacked.testdiet.deletions import in_source_files
from jacked.testdiet.ledger import parse_batches, print_problems, save_ledger
from jacked.testdiet.ledger_command import open_run_ledger
from jacked.testdiet.ledger_rows import coverage_problems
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
from jacked.testdiet.public_words import with_public

__all__ = ["Cobertura", "CoverageError", "CoverageSide", "CovdiffOptions", "Resolved", "compare", "coverage_block",
           "covdiff_command", "held_files", "left_out", "parse_cobertura", "resolve_cobertura"]

_BLOCK = 1 << 16


@dataclass(frozen=True)
class CoverageSide:
    """One side of ``covdiff``: the Cobertura file, the commit that it covers, and the root of its machine.

    ``report_root`` is the absolute folder of the work tree on the machine
    that wrote the file (a hosted runner, or another checkout). With no
    value, the root is the top of this work tree, or the one folder of the
    sources of the file that gives files of the tree.
    """

    xml: Path
    commit: str
    report_root: str | None = None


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
    """The whole number of an attribute in ASCII digits, or None. A sign, a fraction, another digit set is no count.

    >>> _number(" 12 "), _number("\u00b2"), _number("9" * 5000), _number("-1")
    (12, None, None, None)
    """
    text = value.strip() if isinstance(value, str) else ""
    if not (text.isascii() and text.isdigit()):
        return None
    try:
        return int(text)
    except ValueError:  # more digits than int() reads (sys.get_int_max_str_digits)
        return None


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


def left_out(tests: Iterable[str], in_source: Container[str], changed: Iterable[str]) -> dict[str, str | None]:
    """The files that ``compare`` does not compare, each with its reason, or None for a file that it leaves out.

    A test file (it holds a test, and no in-source test) is left out with
    no entry: its lines are test code. A file that the branch changed is
    ``changed``. A production file with an in-source test (a doctest, a
    test function in a module, a vitest or nextest unit test, rulings 39
    and 41) is ``in-source-test``: its coverage is listed as not compared,
    never left out with no trace.

    >>> left_out({"tests/t.py", "src/a.py"}, {"src/a.py"}, {"src/b.py"})
    {'src/a.py': 'in-source-test', 'src/b.py': 'changed', 'tests/t.py': None}
    """
    tests = set(tests)
    reasons: dict[str, str | None] = {path: "in-source-test" for path in tests if path in in_source}
    reasons.update({path: "changed" for path in changed})
    reasons.update({path: None for path in tests if path not in in_source})
    return dict(sorted(reasons.items()))


def compare(before: Resolved, after: Resolved, left: Mapping[str, str | None]) -> tuple[list[dict], list[dict]]:
    """The lost lines and the files that are not compared, from two resolved sides and the files ``left`` out.

    ``left`` comes from ``left_out``. Each other file loses each line that
    it covered before and does not cover after; a file that the after side
    does not hold covers no line. A name of ``not_read`` on either side is
    not compared, with its reason, and it is no lost file.

    >>> a = Resolved({"src/a.py": frozenset({1, 2}), "src/b.py": frozenset({5})}, {})
    >>> compare(a, Resolved({"src/a.py": frozenset({1})}, {}), {"src/b.py": "changed"})
    ([{'file': 'src/a.py', 'lines': [2]}], [{'file': 'src/b.py', 'reason': 'changed'}])
    """
    not_compared = {**after.not_read, **before.not_read}
    lost = []
    for path in sorted(set(before.lines) | set(after.lines)):
        if path in not_compared:
            continue
        if path in left:
            if left[path] is not None:
                not_compared[path] = left[path]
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


def _choice(side: CoverageSide, which: str, top: Path) -> RootChoice:
    if side.report_root:
        return RootChoice(side=which, roots=(side.report_root,), given=True)
    return RootChoice(side=which, roots=tuple(dict.fromkeys((os.path.abspath(top), os.path.realpath(top)))),
                      given=False)


def held_files(top: Path, base_tree: str, base: Baseline) -> tuple[frozenset[str], frozenset[str]]:
    """The files that hold a test of the baseline (ruling 17), and those of them that hold production code.

    The second set comes from the deletion rules (``deletions.in_source_files``,
    rulings 39 and 41): a file whose tests are in-source tests.
    """
    by_id = baseline_files(top, base_tree, base)
    return frozenset(by_id.values()), frozenset(in_source_files(top, base_tree, base, by_id))


def coverage_block(before: CoverageSide, after: CoverageSide, place: LedgerPlace,
                   held: tuple[frozenset[str], frozenset[str]]) -> dict:
    """The coverage block of the two sides: the SHA-256 and the tree of each, the lost lines, the files not compared.

    ``held`` comes from ``held_files``. The changed files are the paths
    that differ between the two trees. Each side takes its own root
    (``covresolve.resolve_side``). A commit that is not in the repository,
    a file that cannot be read, and a side that resolves no file of its
    tree raise ``CoverageError``.
    """
    top = Path(place.top)
    trees = (_tree_of(top, before.commit, "before"), _tree_of(top, after.commit, "after"))
    reads = (parse_cobertura(before.xml), parse_cobertura(after.xml))
    sides = [resolve_side(read, treefiles.tree_paths(top, tree_hash), _choice(side, which, top))
             for read, tree_hash, side, which in zip(reads, trees, (before, after), ("before", "after"))]
    changed = frozenset(outside_paths(top, None, trees[0], trees[1]))
    lost, not_compared = compare(sides[0], sides[1], left_out(held[0], held[1], changed))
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
        held = held_files(Path(place.top), value["base_tree"], base)
        block = coverage_block(options.before, options.after, place, held)
        shape = coverage_problems(block, Path(place.top))
        if shape:
            print_problems([Problem(None, f"covdiff made a coverage block that ledger verify refuses ({shape[0]}); "
                                          "nothing is written")])
            return 1
        if private_fields(block, with_public(privacy.check_values(True), place.top, value.get("base_tree"))):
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
