"""The HTML report of a test diet run: ``ReportInputs`` and ``render_report``.

The report is one HTML file with its own small style sheet. It loads
nothing from the network, and each value is escaped. It holds test IDs,
numbers and evidence text: no failure text, no failure type and never the
machine identity. The sections come in this order: the facts, the proposed
rows, the rows that need a proof and have none, each cut, speed and fix
row, the failing sets that return, the lines of loss, the coverage block,
the changed files that hold no test, the numbers, and the share of the
time. ``render_report`` is a pure function; ``diet_report_command`` reads
its inputs.
"""

from __future__ import annotations

import html
from collections.abc import Mapping
from dataclasses import dataclass, field

from jacked.testdiet.diet_numbers import Control, Saving, seconds_by_test
from jacked.testdiet.ledger_model import EVIDENCE, has_text
from jacked.testdiet.ledger_proofs import proof_rule
from jacked.testdiet.loss import LossReport
from jacked.testdiet.model import RunData, RunMeta, clean_text, one_line

#: The words of each reason of a file that the coverage block does not compare.
#: The mark of a page of ``jacked tests report``. The command replaces an existing file only when it holds this mark.
GENERATOR = '<meta name="generator" content="jacked tests report">'

REASON_TEXT = {"changed": "changed in the branch", "two-files": "two sources give two files of the tree",
               "not-in-tree": "no source gives a file of the tree",
               "in-source-test": "a production file with an in-source test (a doctest or a test in the module)"}
NO_FINAL = "no final gate: this report compares no times"
#: The marks of the rows that the report shows with their evidence and proof.
SHOWN_MARKS = ("delete", "consolidate", "speed", "fix")

_STYLE = """
:root { color-scheme: light; }
body { margin: 0 auto; max-width: 60rem; padding: 2rem 1.5rem 4rem; background: #fbfaf7; color: #1d1f21;
  font: 15px/1.55 Charter, "Bitstream Charter", "Sitka Text", Cambria, serif; }
h1 { font-size: 1.6rem; margin: 0 0 1.5rem; }
h2 { font-size: 1.15rem; margin: 2.2rem 0 0.6rem; padding-bottom: 0.25rem; border-bottom: 1px solid #d9d6cf; }
h3 { font-size: 1rem; margin: 1.4rem 0 0.3rem; }
code, .id { font: 0.86em/1.4 ui-monospace, "SF Mono", Menlo, Consolas, monospace; overflow-wrap: anywhere; }
table { border-collapse: collapse; width: 100%; margin: 0.4rem 0 1rem; }
th, td { text-align: left; vertical-align: top; padding: 0.3rem 0.6rem 0.3rem 0; border-bottom: 1px solid #e7e4dd; }
th { font-weight: 600; color: #3a3d42; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 0.2rem 1.2rem; margin: 0.4rem 0 1rem; }
dt { font-weight: 600; color: #3a3d42; }
dd { margin: 0; }
.muted { color: #5b5f66; }
"""


@dataclass(frozen=True)
class ReportInputs:
    """Each value that the report shows. ``final`` is None with no final gate; then the report compares no times.

    ``loss_note`` says why the loss report is not there. ``changed`` holds
    (path, batch) of each changed file that holds no test. ``share`` is the
    value of ``diet_numbers.time_share``.
    """

    ledger: Mapping
    baseline: tuple[RunMeta, RunData]
    final: tuple[RunMeta, RunData] | None = None
    loss: LossReport | None = None
    loss_note: str | None = None
    control: Control | None = None
    saving: Saving | None = None
    noise: float | None = None
    share: Mapping = field(default_factory=dict)
    changed: tuple[tuple[str, int], ...] = ()


def _e(value) -> str:
    """A stored value as page text: one line, each format character an escape, no control character, then escaped.

    The page is where a person approves the cuts, so a bidi control or a
    zero-width character must not turn a test ID around or hide text
    (``one_line``), and a control character never reaches it
    (``clean_text``, as on standard error).
    """
    return html.escape("none" if value is None else clean_text(one_line(value)), quote=True)


def _id(value) -> str:
    return f'<span class="id">{_e(value)}</span>'


def _ids(values) -> str:
    """The IDs of a list, or "none" for an empty list."""
    return _id(", ".join(values)) if values else _e(None)


def _table(headers: list[str], rows: list[list[str]], numeric: tuple[int, ...] = ()) -> str:
    """A table of ``rows``, whose cells are HTML already. An empty table is the word "none"."""
    if not rows:
        return '<p class="muted">none</p>'
    cls = [' class="num"' if index in numeric else "" for index in range(len(headers))]
    head = "".join(f"<th{c}>{_e(h)}</th>" for c, h in zip(cls, headers))
    body = "".join("<tr>" + "".join(f"<td{c}>{cell}</td>" for c, cell in zip(cls, row)) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _seconds(value: float | None) -> str:
    return "not recorded" if value is None else f"{value:.1f} s"


def _plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count} {word if count == 1 else many or word + 's'}"


def ranges(lines: list[int]) -> str:
    """The line numbers as ranges: ``[13, 14, 15, 20]`` gives "13-15, 20".

    >>> ranges([13, 14, 15, 16, 20]), ranges([4])
    ('13-16, 20', '4')
    """
    parts, start = [], None
    for index, number in enumerate(lines):
        start = number if start is None else start
        if index + 1 == len(lines) or lines[index + 1] != number + 1:
            parts.append(str(number) if start == number else f"{start}-{number}")
            start = None
    return ", ".join(parts)


def _rows(ledger: Mapping) -> list[Mapping]:
    rows = ledger.get("rows")
    return [row for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []


def _facts(inputs: ReportInputs) -> str:
    meta, _ = inputs.baseline
    ledger = inputs.ledger
    final = NO_FINAL if inputs.final is None else (
        f"{_id(inputs.final[0].id)}, commit {_id(inputs.final[0].tree.commit if inputs.final[0].tree else None)}")
    items = [("Base tree", _id(ledger.get("base_tree"))),
             ("Baseline run", f"{_id(meta.id)}, commit {_id(meta.tree.commit if meta.tree else None)}, "
                              f"verdict {_e(meta.verdict)}"),
             ("Final gate", final), ("Machine", _e(meta.machine)), ("Scope", _e(ledger.get("scope")))]
    return "<dl>" + "".join(f"<dt>{_e(name)}</dt><dd>{value}</dd>" for name, value in items) + "</dl>"


def _proposed(ledger: Mapping) -> str:
    rows = sorted((row for row in _rows(ledger) if row.get("status") == "proposed"),
                  key=lambda row: (row.get("protected") is None, str(row.get("key"))))
    return _table(["Key", "Test", "Mark", "Kind", "Protected", "Keeper", "Renamed to"],
                  [[_e(row.get("key")), _id(row.get("id")), _e(row.get("mark")), _e(row.get("kind")),
                    _e(row.get("protected")), _id(row.get("keeper")), _ids(row.get("renamed_to") or [])]
                   for row in rows])


def _unproved(ledger: Mapping) -> str:
    rows = [row for row in _rows(ledger) if proof_rule(row) is not None and row.get("proof") is None]
    return _table(["Key", "Test", "Mark", "Kind", "Proof that it needs"],
                  [[_e(row.get("key")), _id(row.get("id")), _e(row.get("mark")), _e(row.get("kind")),
                    _e(" or ".join(proof_rule(row)))] for row in rows])


def _proof(proof) -> str:
    if not isinstance(proof, Mapping):
        return "none"
    results = ", ".join(f"{name} {proof[name]}" for name in ("subject", "keeper", "after", "rest") if proof.get(name))
    commits = proof.get("commits")
    if isinstance(commits, Mapping):
        commit = f"subject commit {_id(commits.get('subject'))}, after commit {_id(commits.get('after'))}"
    else:
        commit = f"commit {_id(proof.get('commit'))}"
    return f"method {_e(proof.get('method'))}; {_e(results or 'no result')}; {commit}"


def _shown(ledger: Mapping) -> str:
    rows = [row for row in _rows(ledger) if row.get("mark") in SHOWN_MARKS]
    if not rows:
        return '<p class="muted">none</p>'
    parts = []
    for row in rows:
        items = [("Test", _id(row.get("id"))), ("Status", _e(row.get("status"))), ("Batch", _e(row.get("batch"))),
                 ("Keeper", _id(row.get("keeper"))), ("Renamed to", _ids(row.get("renamed_to") or [])),
                 ("Dead target", _id(row.get("dead_target"))), ("Protected", _e(row.get("protected")))]
        items += [(name, _e(row.get(name))) for name in EVIDENCE if has_text(row.get(name))]
        items.append(("Proof", _proof(row.get("proof"))))
        body = "".join(f"<dt>{_e(name)}</dt><dd>{value}</dd>" for name, value in items)
        kind = f" {row.get('kind')}" if row.get("kind") else ""
        parts.append(f"<h3>{_e(row.get('key'))}: {_e(str(row.get('mark')) + kind)}</h3><dl>{body}</dl>")
    return "".join(parts)


def _failing_sets(ledger: Mapping) -> str:
    sets = ledger.get("failing_sets")
    items = [item for item in sets if isinstance(item, Mapping)] if isinstance(sets, list) else []
    return _table(["Signature", "Tests", "On the base branch", "Verdict", "Row"],
                  [[_id(item.get("signature")), "<br>".join(_id(t) for t in item.get("tests") or []),
                    _e(item.get("base")), _e(item.get("verdict")), _e(item.get("row"))] for item in items])


def _loss(inputs: ReportInputs) -> str:
    loss = inputs.loss
    if loss is None:
        return f"<p>loss not read{': ' + _e(inputs.loss_note) if inputs.loss_note else ''}</p>"
    lists = [("Removed tests", [_id(name) for name in loss.removed]),
             ("Moved", [f"{_id(old)} to {_id(new)}" for old, new in loss.moved]),
             ("Fewer assertions", [_id(name) for name in loss.fewer_assertions]),
             ("Fewer cases", [f"{_id(name)}: {before} to {now}" for name, before, now in loss.fewer_cases]),
             ("Not read", [f"{_id(name)}: {_e(reason)}" for name, reason in loss.not_read]),
             ("Files not read", [f"{_id(path)}: {_e(kind)}" for path, kind in loss.files_not_read])]
    parts = [f"<p>Against the baseline commit {_id(loss.base)}.</p>"]
    for title, items in lists:
        parts.append(f"<h3>{_e(title)}</h3>" + ("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"
                                               if items else '<p class="muted">none</p>'))
    return "".join(parts)


def _coverage(ledger: Mapping) -> str:
    block = ledger.get("coverage")
    if not isinstance(block, Mapping):
        return "<p>coverage not run</p>"
    sides = "".join(f"<dt>{_e(side.capitalize())}</dt><dd>tree {_id((block.get(side) or {}).get('tree'))}, "
                    f"file SHA-256 {_id((block.get(side) or {}).get('xml_sha256'))}</dd>" for side in ("before", "after"))
    lost = _table(["File", "Lost lines"], [[_id(e.get("file")), _e(ranges(e.get("lines") or []))]
                                           for e in block.get("lost") or [] if isinstance(e, Mapping)])
    skipped = _table(["File", "Reason"], [[_id(e.get("file")), _e(REASON_TEXT.get(e.get("reason"), e.get("reason")))]
                                          for e in block.get("not_compared") or [] if isinstance(e, Mapping)])
    return f"<dl>{sides}</dl><h3>Lost lines</h3>{lost}<h3>Files not compared</h3>{skipped}"


def _changed(inputs: ReportInputs) -> str:
    files = _table(["File", "Batch"], [[_id(path), _e(batch)] for path, batch in inputs.changed])
    dead = _table(["Key", "Dead code"], [[_e(row.get("key")), _e(row.get("dead_code"))]
                                         for row in _rows(inputs.ledger) if has_text(row.get("dead_code"))])
    return f"{files}<h3>The dead code of each row</h3>{dead}"


def _run_row(label: str, meta: RunMeta, data: RunData) -> list[str]:
    seconds = [value for value in seconds_by_test(data).values() if value is not None]
    load = "not recorded" if meta.load_start is None and meta.load_end is None else " to ".join(
        "not recorded" if value is None else f"{value:.1f}" for value in (meta.load_start, meta.load_end))
    return [f"{_e(label)} {_id(meta.id)}", _e(_seconds(meta.child_cpu_seconds)),
            _e(_seconds(sum(seconds) if seconds else None)), _e(_seconds(meta.wall_seconds)), _e(load)]


def _numbers(inputs: ReportInputs) -> str:
    runs = [_run_row("Baseline", *inputs.baseline)]
    if inputs.final is not None:
        runs.append(_run_row("Final gate", *inputs.final))
    table = _table(["Run", "Processor seconds", "Sum of the test seconds", "Wall time", "Load (start to end)"], runs)
    if inputs.final is None:
        return f"{table}<p>{NO_FINAL}</p>"
    parts = [table]
    ctl = inputs.control
    if ctl is None or ctl.ratio is None:
        parts.append("<p>no control: no test is in both runs, in no row and in a file that the branch did not "
                     "change</p>")
    else:
        parts.append(f"<p>The control: {_plural(ctl.tests, 'test')}, {_e(_seconds(ctl.seconds_before))} before and "
                     f"{_e(_seconds(ctl.seconds_after))} after, ratio {ctl.ratio:.3f}.</p>")
    if ctl is not None and ctl.no_file:
        parts.append(f"<p>{_plural(ctl.no_file, 'test has', 'tests have')} no file and are in no group.</p>")
    shared = ctl.shared_change if ctl is not None else ()
    parts.append("<h3>Shared changes of the control</h3>" + (
        "<ul>" + "".join(f"<li>{_id(path)}</li>" for path in shared) + "</ul>" if shared
        else '<p class="muted">none</p>'))
    parts.append("<p>noise not measured</p>" if inputs.noise is None else f"<p>Noise: {inputs.noise * 100:.1f}%</p>")
    found = inputs.saving
    if found is not None:
        ratio = "" if found.ratio is None else f", ratio {found.ratio:.3f}"
        parts.append(f"<p>The touched tests: {_e(_seconds(found.seconds_before))} before and "
                     f"{_e(_seconds(found.seconds_after))} after{ratio}. Verdict: {_e(found.verdict)} "
                     f"({_e(found.why)}).</p>")
    return "".join(parts)


def _share(share: Mapping) -> str:
    if not share or share.get("share") is None:
        head = "<p>The baseline has no test seconds, so the share of the done areas is not known.</p>"
    else:
        head = (f"<p>The done areas cover {_e(_seconds(share['covered']))} of {_e(_seconds(share['total']))}: "
                f"{share['share'] * 100:.0f}%.</p>")
    rows = [[_id(e["file"]) if e.get("file") is not None else _e(f"{_plural(e['tests'], 'test')} with no file"),
             _e(e.get("tests")), _e(_seconds(e.get("seconds")))] for e in share.get("remaining") or []]
    return head + "<h3>Each remaining file, largest first</h3>" + _table(["File", "Tests", "Seconds"], rows, (1, 2))


def render_report(inputs: ReportInputs) -> str:
    """The report as one HTML page. It reads nothing; each value comes from ``inputs``."""
    sections = [("facts", "The facts", _facts(inputs)), ("proposed", "Proposed rows", _proposed(inputs.ledger)),
                ("unproved", "Rows that need a proof and have none", _unproved(inputs.ledger)),
                ("rows", "Each cut, speed and fix row", _shown(inputs.ledger)),
                ("failing-sets", "Failing sets that return", _failing_sets(inputs.ledger)),
                ("loss", "Loss against the baseline commit", _loss(inputs)),
                ("coverage", "Coverage", _coverage(inputs.ledger)),
                ("changed", "Changed files that hold no test", _changed(inputs)),
                ("numbers", "The numbers", _numbers(inputs)),
                ("share", "The share of the time", _share(inputs.share))]
    body = "".join(f'<section id="{name}"><h2>{_e(title)}</h2>{content}</section>' for name, title, content in sections)
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">{GENERATOR}<title>Test diet report</title>'
            f"<style>{_STYLE}</style></head><body><h1>Test diet report</h1>{body}</body></html>\n")
