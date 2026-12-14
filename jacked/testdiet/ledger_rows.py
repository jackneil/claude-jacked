"""The checks of a ledger that read only the ledger: the types, the keys, the evidence and the rules of a row.

``check_static`` runs them on a ``Check``: ``jacked.testdiet.ledger.verify_ledger``
calls it first, and then the checks that read git and the history store.
``static_problems`` runs them on a ledger alone and returns the problems
(for a caller with no repository, and for the tests). No check here starts
a process.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from jacked.testdiet import deadtarget, privacy, treelookup
from jacked.testdiet.ledger_model import (
    LedgerPlace,
    AREA_STATES,
    COVERAGE_FIELDS,
    COVERAGE_SIDE_FIELDS,
    CUT_KINDS,
    CUTS,
    EVIDENCE,
    KEY_RE,
    LEDGER_FIELDS,
    LEDGER_VERSION,
    LOST_FIELDS,
    MARKS,
    METHODS,
    NOT_COMPARED_FIELDS,
    NOT_COMPARED_REASONS,
    PROOF_FIELDS,
    RESULTS,
    ROW_FIELDS,
    SET_VERDICTS,
    AREA_FIELDS,
    BLOB_FIELDS,
    BLOB_NAMES,
    COMMITS_FIELDS,
    FAILING_SET_FIELDS,
    SHA256_RE,
    STATUSES,
    Check,
    Problem,
    has_text,
    is_hex,
    private_fields,
    protected_renames,
    unknown_fields,
)
from jacked.testdiet.model import one_line
from jacked.testdiet.public_words import check_machine

#: The row fields that are text or null.
_TEXT_FIELDS = (*EVIDENCE, "kind", "area", "dead_target", "keeper", "protected", "tier_runner", "tier_cadence",
                "restore_reason")


def static_problems(ledger, top: Path) -> list[Problem]:
    """Return each problem of ``ledger`` that the ledger alone shows. ``top`` is the top of the work tree."""
    check = Check(ledger=ledger if isinstance(ledger, Mapping) else {}, place=None)
    if not isinstance(ledger, Mapping):
        check.add(None, "the ledger is not a JSON object")
        return check.problems
    check_static(check, top)
    return check.problems


def check_static(check: Check, top: Path) -> None:
    """Add the problems of the ledger fields and of each row, and fill ``check.rows`` with the valid rows."""
    ledger = check.ledger
    _ledger_fields(check)
    rows = ledger.get("rows")
    if not isinstance(rows, list):
        check.add(None, "the field rows is not a list of rows")
        rows = []
    for index, row in enumerate(rows):
        label, ok = _row_shape(check, index, row)
        if ok:
            check.rows.append((label, row))
    _keys(check, rows)
    for label, row in check.rows:
        _row_rules(check, label, row, top)
    _renames(check)
    _heirs(check)
    _areas(check, top)
    _failing_sets(check)
    _coverage(check, top)
    _privacy(check)


def _ledger_fields(check: Check) -> None:
    ledger = check.ledger
    unknown_fields(check, None, ledger, LEDGER_FIELDS)
    if ledger.get("version") != LEDGER_VERSION or isinstance(ledger.get("version"), bool):
        check.add(None, f"the ledger version is not {LEDGER_VERSION}")
    if not is_hex(ledger.get("base_tree")):
        check.add(None, "the field base_tree is not a tree hash")
    for name in ("gate_command_sha", "baseline_sha"):
        value = ledger.get(name)
        if value is not None and not (isinstance(value, str) and SHA256_RE.fullmatch(value)):
            check.add(None, f"the field {name} is not a SHA-256")
    for name in ("scope", "baseline_run", "id_command_sha"):
        if ledger.get(name) is not None and not isinstance(ledger.get(name), str):
            check.add(None, f"the field {name} is not text")
    for name, kind, what in (("areas", Mapping, "an object"), ("failing_sets", list, "a list"),
                             ("batches", Mapping, "an object")):
        if ledger.get(name) is not None and not isinstance(ledger.get(name), kind):
            check.add(None, f"the field {name} is not {what}")


def _row_shape(check: Check, index: int, row) -> tuple[str, bool]:
    """Return the label of the row, and True when each field has the right type and a known value."""
    if not isinstance(row, Mapping):
        label = f"row {index + 1}"
        check.add(label, "the row is not a JSON object")
        return label, False
    key = row.get("key")
    label = key if isinstance(key, str) else f"row {index + 1}"
    before = len(check.problems)
    unknown_fields(check, label, row, ROW_FIELDS)
    if not has_text(row.get("id")):
        check.add(label, "the field id is not a test ID")
    for name, values in (("mark", MARKS), ("status", STATUSES)):
        if row.get(name) not in values or not isinstance(row.get(name), str):
            check.add(label, f"the {name} {one_line(row.get(name))} is not known")
    for name in _TEXT_FIELDS:
        if row.get(name) is not None and not isinstance(row.get(name), str):
            check.add(label, f"the field {name} is not text")
    if isinstance(row.get("kind"), str) and row["kind"] not in CUT_KINDS:
        check.add(label, f"the kind {one_line(row['kind'])} is not known")
    batch = row.get("batch")
    if batch is not None and (isinstance(batch, bool) or not isinstance(batch, int) or batch < 1):
        check.add(label, "the field batch is not a batch number")
    renamed = row.get("renamed_to")
    if renamed is not None and not (isinstance(renamed, list) and all(has_text(r) for r in renamed)):
        check.add(label, "renamed_to is not a list of test IDs")
    _proof_shape(check, label, row.get("proof"))
    return label, len(check.problems) == before


def _proof_shape(check: Check, label: str, proof) -> None:
    if proof is None:
        return
    if not isinstance(proof, Mapping):
        check.add(label, "the field proof is not an object")
        return
    unknown_fields(check, label, proof, PROOF_FIELDS)
    if isinstance(proof.get("commits"), Mapping):
        unknown_fields(check, label, proof["commits"], COMMITS_FIELDS)
    if isinstance(proof.get("blobs"), Mapping):
        for name in sorted(set(proof["blobs"]) - set(BLOB_NAMES), key=str):
            check.add(label, f"the proof blob {one_line(name)} is not subject, keeper or after")
        for entry in proof["blobs"].values():
            if isinstance(entry, Mapping):
                unknown_fields(check, label, entry, BLOB_FIELDS)
    method = proof.get("method")
    if method not in METHODS or not isinstance(method, str):
        check.add(label, f"the proof method {one_line(method)} is not known")
    for name in ("subject", "keeper", "after", "rest"):
        if proof.get(name) is not None and proof.get(name) not in RESULTS:
            check.add(label, f"the proof result {name} is not failed, passed or null")


def _keys(check: Check, rows: list) -> None:
    keys = [row.get("key") for row in rows if isinstance(row, Mapping)]
    for index, row in enumerate(rows):
        key = row.get("key") if isinstance(row, Mapping) else None
        if isinstance(row, Mapping) and not (isinstance(key, str) and KEY_RE.fullmatch(key)):
            check.add(key if isinstance(key, str) else f"row {index + 1}",
                      "the key is not R and three digits or more (for example R001)")
    for key, count in sorted(Counter(k for k in keys if isinstance(k, str)).items()):
        if count > 1:
            check.add(None, f"two rows have the key {one_line(key)}")
    # R5-2: two cut rows of one ID are no static problem, in one batch or in two. A row explains only its own batch
    # (ruling 52), and the accounting of a batch gives each cut row one test at least (ruling 46).


def _row_rules(check: Check, label: str, row: Mapping, top: Path) -> None:
    mark, kind, status = row["mark"], row.get("kind"), row["status"]
    if mark in CUTS:
        if kind is None:
            check.add(label, f"a {mark} row needs a kind")
        for name in EVIDENCE:
            if not has_text(row.get(name)):
                check.add(label, f"the evidence field {name} is empty")
        if mark == "consolidate" and not has_text(row.get("keeper")) and not row.get("renamed_to"):
            check.add(label, "a consolidate row needs a keeper or a renamed_to that is not empty")
        if row.get("protected") is not None and status != "proposed":
            check.add(label, f"a protected {mark} row must have the status proposed")
    if kind in ("duplicate", "covered") and not has_text(row.get("keeper")):
        check.add(label, f"a {kind} row needs a keeper")
    if kind == "dead-target" and deadtarget.parse_form(row.get("dead_target"), top) is None:
        check.add(label, "a dead-target row needs dead_target: skip, a path, or path::name")
    if status == "proposed":
        # Ruling 54: a rename of a protected test needs the approval of a cut, so it can be proposed too.
        if mark not in CUTS and not protected_renames(row):
            check.add(label, "only a delete or a consolidate row, or a row that renames a protected test, can be "
                             "proposed")
        if row.get("batch") is not None:
            check.add(label, "a proposed row has no batch")
    if mark == "tier" and not (has_text(row.get("tier_runner")) and has_text(row.get("tier_cadence"))):
        check.add(label, "a tier row needs tier_runner and tier_cadence")


def _heirs(check: Check) -> None:
    """F4 of the review: an ID that an applied protected row renamed or split to stays protected.

    A row of a later batch, or of no batch, that cuts that ID or renames it
    needs ``protected`` too. With it, the gates of a protected row apply:
    a cut must be proposed, and a rename goes through the rename gate.
    """
    heirs: dict[str, tuple[str, Mapping]] = {}
    for label, row in check.rows:
        if row["status"] == "applied" and isinstance(row.get("batch"), int):
            for new in protected_renames(row):
                heirs.setdefault(new, (label, row))
    for label, row in check.rows:
        origin = heirs.get(row["id"])
        if origin is None or row.get("protected") is not None:
            continue
        first_label, first = origin
        later = not isinstance(row.get("batch"), int) or row["batch"] > first["batch"]
        renames = any(new != row["id"] for new in row.get("renamed_to") or [])
        if later and (row["mark"] in CUTS or renames):
            check.add(label, f"the test {one_line(row['id'])} is protected: the protected row {one_line(first_label)} "
                             f"of batch {first['batch']} renamed {one_line(first['id'])} to it, so this row needs "
                             "protected, as each row of a protected test does")


def _renames(check: Check) -> None:
    """Ruling 46: two or more rows of one batch that name one new ID merge tests, and a merge is a cut.

    Only a consolidate row can be a part of a merge, so each cut gate
    applies to it (the evidence fields, and proposed for a protected test).
    Each row of another mark that is a part of a merge is refused. A split
    (one row, many new IDs) is allowed for each mark. A row that names its
    own test renames nothing, so it is left out. The rule reads one batch at
    a time (R5-2, ruling 52); the rows with no batch are one group, the next
    batch.
    """
    targets = Counter((_batch_of(row), new) for _, row in check.rows for new in set(row.get("renamed_to") or [])
                      if new != row["id"])
    for label, row in check.rows:
        if row["mark"] == "consolidate":
            continue
        for new in sorted(set(row.get("renamed_to") or [])):
            if new != row["id"] and targets[(_batch_of(row), new)] > 1:
                check.add(label, f"the row is a part of a merge: {targets[(_batch_of(row), new)]} rows name the new ID "
                                 f"{one_line(new)} in renamed_to, and a merge is a cut, so only consolidate rows "
                                 "can merge tests")


def _batch_of(row: Mapping) -> int | None:
    """The batch of a row for a cross-row rule: its number, or None for each row that is not yet in a batch."""
    batch = row.get("batch")
    return batch if isinstance(batch, int) else None


def _areas(check: Check, top: Path) -> None:
    areas = check.ledger.get("areas")
    if not isinstance(areas, Mapping):
        return
    seen: Counter[str] = Counter()
    for area in areas.values():
        if not isinstance(area, Mapping) or not isinstance(area.get("files"), list):
            check.add(None, "an area is not an object with a list of files")
            continue
        unknown_fields(check, None, area, AREA_FIELDS)
        if area.get("state") not in AREA_STATES:
            check.add(None, f"the area state {one_line(area.get('state'))} is not open or done")
        for path in area["files"]:
            if not isinstance(path, str) or treelookup.relative_path(path, root=top) != path:
                check.add(None, f"the area file {one_line(path)} is not a relative path in the work tree")
            else:
                seen[path] += 1
    for path, count in sorted(seen.items()):
        if count > 1:
            check.add(None, f"the file {one_line(path)} is in two areas")


def _failing_sets(check: Check) -> None:
    sets = check.ledger.get("failing_sets")
    if not isinstance(sets, list):
        return
    fixable = {row["key"] for _, row in check.rows if row["mark"] in ("fix", *CUTS)}
    for item in sets:
        if not isinstance(item, Mapping):
            check.add(None, "a failing set is not an object")
            continue
        unknown_fields(check, None, item, FAILING_SET_FIELDS)
        if not (isinstance(item.get("signature"), str) and SHA256_RE.fullmatch(item["signature"])):
            check.add(None, "the signature of a failing set is not a SHA-256")
        tests = item.get("tests")
        if not (isinstance(tests, list) and tests and all(has_text(test_id) for test_id in tests)):
            check.add(None, "the tests of a failing set are not a list of test IDs")
        if item.get("verdict") not in SET_VERDICTS:
            check.add(None, f"the failing set verdict {one_line(item.get('verdict'))} is not known")
        elif item["verdict"] == "brittle" and item.get("row") not in fixable:
            check.add(None, "a brittle failing set names no fix row or cut row")
        if item.get("base") not in RESULTS:
            check.add(None, "the base of a failing set is not passed or failed")


def coverage_problems(block, top: Path) -> list[str]:
    """The lines of the shape check of the coverage ``block`` (ruling 32). ``covdiff`` runs it before it writes."""
    value = {"coverage": block}
    check = Check(ledger=value, place=LedgerPlace(store=top, ledger_dir=top, top=top))
    _coverage(check, top)
    return [problem.text for problem in check.problems]


def _coverage(check: Check, top: Path) -> None:
    """Ruling 32: the shape of the coverage block, each unknown key refused. Its trees are checked by covdiff and
    the report on the final tree only (ruling 44), never here."""
    block = check.ledger.get("coverage")
    if block is None:
        return
    if not isinstance(block, Mapping):
        check.add(None, "the field coverage is not an object")
        return
    unknown_fields(check, None, block, COVERAGE_FIELDS)
    for side in ("before", "after"):
        value = block.get(side)
        if not (isinstance(value, Mapping) and set(COVERAGE_SIDE_FIELDS) <= set(value)):
            check.add(None, f"the coverage block {side} is not an object with xml_sha256 and tree")
            continue
        unknown_fields(check, None, value, COVERAGE_SIDE_FIELDS)
        if not (isinstance(value["xml_sha256"], str) and SHA256_RE.fullmatch(value["xml_sha256"])):
            check.add(None, f"the coverage block {side} has no valid xml_sha256")
        if not is_hex(value["tree"]):
            check.add(None, f"the coverage block {side} has no valid tree")
    for name, fields, valid, what in (
            ("lost", LOST_FIELDS, lambda e: _lost_entry(e, top), "a relative file and its sorted line numbers"),
            ("not_compared", NOT_COMPARED_FIELDS,
             lambda e: _tracked(e.get("file"), top) and e.get("reason") in NOT_COMPARED_REASONS,
             "a relative file and a known reason")):
        entries = block.get(name)
        if not isinstance(entries, list):
            check.add(None, f"the field {name} of the coverage block is not a list")
            continue
        for entry in entries:
            if isinstance(entry, Mapping):
                unknown_fields(check, None, entry, fields)
            if not (isinstance(entry, Mapping) and valid(entry)):
                check.add(None, f"a {name} entry of the coverage block is not {what}")


def _tracked(path, top: Path) -> bool:
    """True when ``path`` is a normal relative path inside the top: the only file name that the ledger keeps."""
    return isinstance(path, str) and treelookup.relative_path(path, root=top) == path


def _lost_entry(entry: Mapping, top: Path) -> bool:
    lines, path = entry.get("lines"), entry.get("file")
    return (_tracked(path, top) and isinstance(lines, list)
            and bool(lines) and all(type(n) is int and n > 0 for n in lines) and lines == sorted(set(lines)))


def _privacy(check: Check) -> None:
    """The privacy problems of the ledger and of each row (``privacy_problems``), also in ``check.private``.

    ``check.full_privacy`` looks for each private value of this machine
    (``ids``, and verify on the recording machine); else the home path and
    the host name only (``privacy.check_values``).
    """
    found = privacy_problems(check.ledger, check_machine(check))
    check.private += found
    check.problems += found


def privacy_problems(ledger: Mapping, machine: privacy.Machine) -> list[Problem]:
    """One problem for each field of ``ledger`` and of each of its rows that holds a value of ``machine``.

    Each row counts: a proposed row, a row of a later batch and a row that
    is not valid. The line names the field, never the value.
    """
    problems = []
    for name in sorted((n for n in ledger if n != "rows"), key=str):
        if private_fields(name, machine) or private_fields(ledger[name], machine):
            problems.append(Problem(None, f"the field {_field_name(name)} holds a private value of this machine"))
    rows = ledger.get("rows")
    for index, row in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(row, Mapping):
            continue
        label = row.get("key") if isinstance(row.get("key"), str) else f"row {index + 1}"
        for name in sorted(row, key=str):
            if private_fields(name, machine) or private_fields(row[name], machine):
                problems.append(Problem(label, f"the field {_field_name(name)} holds a private value of this machine"))
    return problems


def _field_name(name) -> str:
    """The name of a field for a problem line. A name that is not a known field is not printed."""
    known = (*LEDGER_FIELDS, *ROW_FIELDS)
    return name if name in known else "(a field that is not known)"
