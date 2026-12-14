"""``jacked tests report``: read the inputs of the report of a test diet run, check them, and write the HTML file.

The ledger is the file ``ledger.json`` of a run folder ``docs/test-diet/<name>``
of the work tree, or of a candidate folder ``jacked-test-diet/<name>`` of the
common git directory (``/test-diet report`` writes no tracked file). The
report refuses, with exit 1 and its lines:

- a ledger whose fields are not valid, or that holds a private value of
  this machine (the line names the field);
- a baseline run that the history of this clone does not hold;
- an ``--after`` run that is not the final gate of the ledger
  (``diet_numbers.final_gate_problem``), or whose tree is not the after
  tree of the last batch outside the run files;
- a coverage block whose trees are not the base tree and the after tree of
  the last batch outside the run files (ruling 44: only here and in
  ``covdiff``, never in ``ledger verify``);
- a value of the report (a run, a loss line, a file name) that holds a
  private value of this machine.

A red baseline is allowed: then the report is a report only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import click

from jacked.atomic_io import atomic_write_bytes
from jacked.regular_file import open_regular_fd
from jacked.testdiet import diet_numbers, history, privacy, record, store, tree, treefiles
from jacked.testdiet.diet_report import GENERATOR, ReportInputs, render_report
from jacked.testdiet.ledger import load_ledger, parse_batches, print_problems, run_folder
from jacked.testdiet.ledger_model import (
    Check,
    LedgerError,
    LedgerPlace,
    MissingObject,
    Problem,
    file_of,
    is_run_folder,
    outside_paths,
    private_fields,
    refuse_links,
    resolve_files,
)
from jacked.testdiet.ledger_rows import check_static
from jacked.testdiet.loss import LossError, loss_report
from jacked.testdiet.model import RunData, RunMeta, error_text, one_line
from jacked.testdiet.public_words import with_public

#: The folder of the common git directory that holds the candidate ledgers of ``/test-diet report``.
CANDIDATES = "jacked-test-diet"


class _Refused(Exception):
    """The report is not written. ``lines`` are its lines."""

    def __init__(self, *lines: str) -> None:
        super().__init__(lines[0] if lines else "")
        self.lines = lines


def _same(a: Path, b: Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def _open(ledger_path: Path) -> tuple[dict, LedgerPlace, str | None]:
    """The ledger, its place and its run folder (None for a candidate ledger of the git directory)."""
    top = tree.work_tree_top(Path(os.getcwd()))
    given = Path(os.path.abspath(ledger_path))
    place = LedgerPlace(store=tree.store_dir(top), ledger_dir=given.parent, top=top)
    folder = run_folder(place)
    candidate = folder is None and _same(given.parent.parent, tree.common_dir(top) / CANDIDATES)
    if given.name != "ledger.json" or not (candidate or is_run_folder(folder)):
        raise _Refused("the report reads the file ledger.json of a run folder docs/test-diet/<name> of the work tree, "
                       f"or of a folder {CANDIDATES}/<name> of the common git directory")
    return load_ledger(given), place, folder


def _test_files(top: Path, meta: RunMeta, data: RunData) -> dict[str, str]:
    """The path from the top of the file of each test of a run, in the tree of the run (rulings 17 and 36)."""
    runner = meta.runner or data.runner
    names = {case.id: case.file or file_of(runner, case.id) for case in data.tests}
    paths = resolve_files(top, meta.tree.tree, treefiles.file_folder(runner, meta.folder), names.values())
    return {test_id: paths[name] for test_id, name in names.items() if name in paths}


def _final_tree(ledger: dict) -> tuple[dict, str, str]:
    entries, problems = parse_batches(ledger.get("batches") or {})
    if problems:
        raise _Refused(*problems)
    if entries:
        return entries, entries[max(entries)]["after"], f"the after tree of batch {max(entries)}"
    return entries, ledger["base_tree"], "base_tree"


def _diff_line(diff: list[str]) -> str:
    return f"{len(diff)} path" + ("" if len(diff) == 1 else "s") + f", such as {one_line(diff[0])}"


def _check_coverage(ledger: dict, place: LedgerPlace, folder: str | None, final: tuple[str, str]) -> None:
    block = ledger.get("coverage")
    if block is None:
        return
    for side, expected, name in (("before", ledger["base_tree"], "base_tree"), ("after", *final)):
        if outside_paths(place.top, folder, expected, block[side]["tree"]):
            raise _Refused(f"the coverage block is not the coverage of the final tree: its {side} tree is not {name} "
                           "outside the run files. Run jacked tests covdiff again.")


@dataclass(frozen=True)
class _FinalPlace:
    """The ledger place, the run folder, and the final tree of the chain with its name, for the final gate."""

    place: LedgerPlace
    folder: str | None
    tree: str
    name: str


def _final_run(after: str, runs: list[RunMeta], base: RunMeta, final: _FinalPlace) -> tuple:
    place, folder, final_tree, name = final.place, final.folder, final.tree, final.name
    meta = store.run_meta(runs, after)
    if meta is None:
        raise _Refused(f"the history of this clone has no run {one_line(after)}")
    why = diet_numbers.final_gate_problem(base, meta)
    if why is not None:
        raise _Refused(why)
    diff = outside_paths(place.top, folder, final_tree, meta.tree.tree)
    if diff:
        raise _Refused(f"the tree of the run {meta.id} is not {name} outside the run files: {_diff_line(diff)}")
    data = history.load_tests(place.store, meta.id)
    if data is None:
        raise _Refused(f"the run {meta.id} has no test data")
    return meta, data


def _changed(ledger: dict, place: LedgerPlace, folder: str | None, test_files: set[str]) -> tuple:
    """Each path that a batch changed and that holds no test, with its batch, the run files left out."""
    entries, _, _ = _final_tree(ledger)
    found = []
    for number in sorted(entries):
        entry = entries[number]
        for path in outside_paths(place.top, folder, entry["before"], entry["after"]):
            if path not in test_files:
                found.append((path, number))
    return tuple(found)


def _inputs(ledger: dict, place: LedgerPlace, folder: str | None, after: str | None) -> ReportInputs:
    runs = store.read_runs(place.store)
    base = store.run_meta(runs, ledger.get("baseline_run"))
    data = history.load_tests(place.store, base.id) if base is not None and base.tree is not None else None
    if data is None:
        raise _Refused("the report needs the baseline run and its test data, and the history of this clone has none")
    # The same rule as the final gate (diet_numbers.final_gate_problem). A candidate ledger has no baseline.json,
    # whose writer (baseline.py) would refuse such a run, so the report is the check.
    why = record.ran_clean(base)
    if why is not None:
        raise _Refused(f"the baseline run {base.id} proves no tree: {why}. Remove the cause, run the gate again, and "
                       "name the run that jacked tests seen returns.")
    _, final_tree, name = _final_tree(ledger)
    _check_coverage(ledger, place, folder, (final_tree, name))
    top = Path(place.top)
    base_files = _test_files(top, base, data)
    files = dict(base_files)
    final = None if after is None else _final_run(after, runs, base, _FinalPlace(place, folder, final_tree, name))
    loss, note = None, None
    try:
        loss = loss_report(top, base.tree.commit)
    except LossError as exc:
        note = str(exc)
    except tree.TreeError as exc:
        note = error_text(exc)
    fields = {}
    if final is not None:
        files = {**files, **_test_files(top, *final)}
        changed = frozenset(outside_paths(top, folder, ledger["base_tree"], final[0].tree.tree))
        control = diet_numbers.control((data, final[1]), ledger, changed, files)
        noise = diet_numbers.noise_of(runs, base)
        fields = {"final": final, "control": control, "noise": noise,
                  "saving": diet_numbers.saving((data, final[1]), control, noise)}
    row_files = {file_of(base.runner or data.runner, new) for row in ledger.get("rows") or []
                 for new in row.get("renamed_to") or []}
    return ReportInputs(ledger=ledger, baseline=(base, data), loss=loss, loss_note=note,
                        share=diet_numbers.time_share(ledger, data, base_files),
                        changed=_changed(ledger, place, folder, set(files.values()) | row_files), **fields)


def _values(inputs: ReportInputs) -> list:
    """Each value of the report that the ledger does not hold: it gets the privacy check of the report."""
    values: list = []
    for meta, _ in [inputs.baseline, *([inputs.final] if inputs.final else [])]:
        values += [meta.id, meta.machine, meta.label]
    if inputs.loss is not None:
        loss = inputs.loss
        values += [loss.removed, loss.moved, loss.fewer_assertions, loss.fewer_cases, loss.not_read,
                   loss.files_not_read]
    values += [inputs.loss_note, inputs.changed, inputs.share.get("remaining"),
               inputs.control.shared_change if inputs.control else ()]
    return [value for value in values if value is not None]


def _check_out(out: Path, place: LedgerPlace) -> None:
    """Refuse an ``--out`` that would replace a run file or a file that is not a report of this command.

    In the folder of the ledger, only ``report.html`` is a place for the
    page: the ledger, ``baseline.json`` and the files of ``proofs/`` are the
    tracked evidence. An existing file anywhere is replaced only when it
    holds ``GENERATOR`` near its start.
    """
    path = Path(os.path.realpath(os.path.abspath(out)))
    folder = Path(os.path.realpath(place.ledger_dir))
    if path.is_relative_to(folder) and path != folder / "report.html":
        raise _Refused(f"--out {one_line(str(out))} is a file of the run folder; the report of a run is its "
                       "report.html, so nothing is written")
    if path.exists():
        try:
            fd = open_regular_fd(path)  # a FIFO or a folder never blocks the command, it is refused
            try:
                head = os.read(fd, 4096)
            finally:
                os.close(fd)
        except OSError as exc:
            raise _Refused(f"--out {one_line(str(out))} cannot be read ({error_text(exc)}), so nothing is written") \
                from None
        if GENERATOR.encode() not in head:
            raise _Refused(f"--out {one_line(str(out))} is a file that jacked tests report did not write; give a new "
                           "path, so nothing is written")


def _write(out: Path, place: LedgerPlace, data: bytes) -> None:
    """Write ``out`` atomically. Below the top or the git directory, no part of its path may be a link."""
    out = Path(os.path.abspath(out))
    for anchor in (Path(place.top), tree.common_dir(Path(place.top))):
        if out.is_relative_to(anchor):
            parts = out.relative_to(anchor).parts
            break
    else:
        anchor, parts = out.parent, (out.name,)
    path = refuse_links(anchor, parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(path, data, new_file_mode=0o644, before_replace=lambda: refuse_links(anchor, parts))


def report_command(ledger_path: Path, after: str | None, out: Path) -> int:
    """``jacked tests report``: write the HTML report of the ledger. Exit 0, or 1 after its lines."""
    try:
        ledger, place, folder = _open(ledger_path)
        check = Check(ledger=ledger, place=place, full_privacy=True)
        check_static(check, Path(place.top))
        if check.problems:
            print_problems(check.problems)
            return 1
        _check_out(out, place)
        inputs = _inputs(ledger, place, folder, after)
        if private_fields(_values(inputs), with_public(privacy.check_values(True), place.top,
                                                       ledger.get("base_tree"))):
            raise _Refused("a value of the report (a run, a loss line or a file name) holds a private value of this "
                           "machine; the report is not written")
        _write(out, place, render_report(inputs).encode("utf-8"))
    except _Refused as exc:
        print_problems([Problem(None, line) for line in exc.lines])
        return 1
    except MissingObject:
        print_problems([Problem(None, f"a tree of the chain {treefiles.NOT_IN_CLONE}")])
        return 1
    except (LedgerError, tree.TreeError, OSError) as exc:
        print_problems([Problem(None, error_text(exc))])
        return 1
    click.echo(one_line(str(out)))
    return 0
