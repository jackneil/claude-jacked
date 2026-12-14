"""The baseline evidence of a run folder: what the baseline checks read, as a run file of git (ruling 53).

``jacked tests ids`` reads the baseline run from the history store of its
clone. At each batch of a ledger that needs the baseline, it compares what
the checks read of that run with ``baseline.json`` of HEAD. When they
differ, it writes the file in the run folder and its SHA-256 to the ledger
field ``baseline_sha`` (``jacked tests ledger baseline`` writes them for a
ledger with no batch). The user commits both with the ledger. ``ledger verify``
of a ledger in the work tree reads the evidence from HEAD, so a clone with
no history store (a fresh clone, a CI runner) gives the result of the clone
that ran ``ids``.

The evidence holds exactly what the checks read (``EVIDENCE_FIELDS``): the
run ID, its runner, folder, commit, tree and command SHA-256, each case of
the run (test ID, state, file), and each other recorded run of the base
tree with the state of each of its cases (the dead-target check). It has no
cap and drops no case. The proof rule of the store (``record.proves`` and
``record.seen_answer``) runs when ``ids`` writes it: the evidence exists
only for a run that proved the base tree then. A run that the store gets
after that is not a part of it.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from jacked.atomic_io import atomic_write_bytes
from jacked.testdiet import history, privacy, public_words, treefiles
from jacked.testdiet.ledger_json import parse_object
from jacked.testdiet.ledger_model import (
    LEDGER_WORDS,
    SHA256_RE,
    Check,
    LedgerError,
    has_text,
    is_hex,
    open_no_link,
    refuse_links,
)
from jacked.testdiet.model import RUNNERS, STATES, one_line

#: The name of the evidence file in its run folder.
EVIDENCE_NAME = "baseline.json"
#: The version of the form of the evidence.
EVIDENCE_SCHEMA = 1
#: The fields of the evidence, and the fields of each other run in it. ``ledger verify`` refuses any other field.
EVIDENCE_FIELDS = ("schema", "run", "runner", "folder", "commit", "tree", "command_sha", "tests", "runs")
OTHER_RUN_FIELDS = ("id", "tests")
#: The words that the evidence uses on purpose: a host name that is one of them is not a hit in it.
_WORDS = LEDGER_WORDS | frozenset(EVIDENCE_FIELDS) | frozenset(OTHER_RUN_FIELDS)
#: What a line about the evidence in git tells the user to do.
_COMMIT = "ledger verify reads the committed evidence, so commit it with the ledger, then run ledger verify"
#: What a line about evidence that is missing or is not the evidence of the ledger tells the user to do.
_WRITE = ("write it with jacked tests ledger baseline <ledger> in the clone that recorded the baseline run, commit "
          "it with the ledger, then run ledger verify")
#: The start of each line of evidence that does not prove the base tree, as for the baseline of the store.
_NO_PROOF = "the baseline run proves no base tree"


def to_evidence(base, ledger: Mapping) -> dict:
    """The evidence of the baseline ``base`` (``baseline.Baseline``) of ``ledger``, as a JSON value."""
    return {"schema": EVIDENCE_SCHEMA, "run": base.run_id, "runner": base.runner, "folder": base.folder,
            "commit": base.commit, "tree": ledger.get("base_tree"), "command_sha": ledger.get("gate_command_sha"),
            "tests": [list(case) for case in base.cases],
            "runs": [{"id": run_id, "tests": [list(case) for case in cases]} for run_id, cases in base.others]}


def evidence_bytes(value: Mapping) -> bytes:
    """The bytes of the evidence file: sorted keys, one space of indent, ASCII, LF line ends.

    >>> evidence_bytes({"b": 1, "a": [1]})
    b'{\\n "a": [\\n  1\\n ],\\n "b": 1\\n}\\n'
    """
    return (json.dumps(value, indent=1, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def private_line(data: bytes, *, full: bool = False, public: frozenset[str] = frozenset()) -> str | None:
    """The line for evidence that holds a private value of this machine, else None.

    ``full`` is True for the writer and for verify on the recording machine:
    each private value of this machine. Else the home path and the host name
    only (``privacy.check_values``). ``public`` holds the host words that the
    base tree publishes (``public_words.public_host_words``): they are not a hit.
    """
    machine = privacy.check_values(full)
    machine = replace(machine, public=public) if public else machine
    if privacy.private_hits(data.decode("utf-8", "replace"), machine, allowed=_WORDS):
        return "the baseline evidence holds a private value of this machine"
    return None


def write_evidence(top: Path, folder: str, data: bytes) -> None:
    """Write ``data`` to ``baseline.json`` of the run folder ``folder`` of the work tree, atomically.

    Each part below ``top`` must not be a link (``refuse_links``), also
    immediately before the rename. A failed write raises ``OSError`` or
    ``LinkError``.
    """
    parts = (*folder.split("/"), EVIDENCE_NAME)
    path = refuse_links(Path(top), parts)
    atomic_write_bytes(path, data, new_file_mode=0o644, before_replace=lambda: refuse_links(Path(top), parts))


def head_bytes(top: Path, folder: str) -> bytes | None:
    """The evidence that HEAD holds in the run folder ``folder``, or None."""
    rel = EVIDENCE_NAME if folder == "." else f"{folder}/{EVIDENCE_NAME}"
    return treefiles.blob_at(Path(top), "HEAD", rel)


def head_evidence(check: Check) -> tuple[dict | None, str]:
    """The fields of the baseline from the evidence of HEAD, or None and the reason, as one line.

    The work-tree file must be the file of HEAD (the values compare, so a
    ``core.autocrlf`` checkout is the same file), its SHA-256 must be the
    ``baseline_sha`` of the ledger, it must hold no private value, and its
    run, tree and command must be the ones that the ledger names.
    """
    ledger, top, folder = check.ledger, Path(check.place.top), check.folder
    if ledger.get("baseline_run") is None:
        return None, "the ledger names no baseline run"
    rel = EVIDENCE_NAME if folder == "." else f"{folder}/{EVIDENCE_NAME}"
    data = head_bytes(top, folder)
    if data is None:
        # A file of the work tree that is not committed needs the commit; with no file, the writer runs first.
        here = (Path(check.place.ledger_dir) / EVIDENCE_NAME).is_file()
        return None, f"HEAD holds no {one_line(rel)}, the baseline evidence: {_COMMIT if here else _WRITE}"
    public = public_words.public_host_words(top, ledger.get("base_tree"), privacy.machine_values().host)
    return evidence_fields(EvidenceBytes(data, _work_tree_bytes(Path(check.place.ledger_dir)), rel), ledger,
                           full=check.full_privacy, public=public)


@dataclass(frozen=True)
class EvidenceBytes:
    """The baseline evidence that ``evidence_fields`` reads: ``data`` of HEAD, ``here`` of the work tree, and its path.

    ``here`` is None when the file of the work tree cannot be read. ``rel``
    is the path of the file from the top.
    """

    data: bytes
    here: bytes | None
    rel: str


def evidence_fields(found: EvidenceBytes, ledger: Mapping, *, full: bool,
                    public: frozenset[str] = frozenset()) -> tuple[dict | None, str]:
    """The fields of the baseline from the evidence ``found``, or None and the reason, as one line. No git.

    ``full`` is the full privacy check and ``public`` its public host words (``private_line``).
    """
    data, here, rel = found.data, found.here, found.rel
    try:
        value = parse_object(data, "the baseline evidence")
        line = _work_tree_line(here, value, rel)
    except LedgerError as exc:
        return None, f"{exc}: {_WRITE}"
    if line is not None:
        return None, line
    if ledger.get("baseline_sha") is None:
        return None, f"the ledger has no baseline_sha, the SHA-256 of the baseline evidence: {_WRITE}"
    if hashlib.sha256(data).hexdigest() != ledger.get("baseline_sha"):
        return None, f"the SHA-256 of {one_line(rel)} is not the baseline_sha of the ledger: {_WRITE}"
    line = private_line(data, full=full, public=public)
    return _fields(value, ledger) if line is None else (None, line)


def _work_tree_bytes(ledger_dir: Path) -> bytes | None:
    """The evidence file of the run folder ``ledger_dir`` in the work tree, or None when it cannot be opened."""
    try:
        fd = open_no_link(ledger_dir, (EVIDENCE_NAME,))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def _work_tree_line(here: bytes | None, committed: Mapping, rel: str) -> str | None:
    """The line when the evidence file of the work tree is missing, does not parse, or is not the evidence of HEAD."""
    if here is None:
        return f"the baseline evidence {one_line(rel)} is not in the work tree as HEAD holds it: {_COMMIT}"
    try:
        copy = parse_object(here, "the baseline evidence in the work tree")
    except LedgerError:
        # HEAD holds good evidence (it parsed), so the fix is the copy of HEAD, not a new write.
        return (f"the baseline evidence {one_line(rel)} in the work tree does not parse, so restore it from HEAD "
                f"(git checkout HEAD -- {one_line(rel)}), then run ledger verify")
    if copy != committed:
        return f"the baseline evidence {one_line(rel)} in the work tree is not the one of HEAD: {_COMMIT}"
    return None


def _fields(value: Mapping, ledger: Mapping) -> tuple[dict | None, str]:
    """The fields of ``baseline.Baseline`` from the evidence ``value`` of ``ledger``, or None and the reason."""
    shape = _shape_problem(value)
    if shape is not None:
        return None, f"the baseline evidence is not in the form of jacked tests ledger baseline ({shape}): {_WRITE}"
    if value["run"] != ledger.get("baseline_run"):
        return None, (f"{_NO_PROOF}: the baseline evidence is of the run {one_line(value['run'])}, and the ledger "
                      f"names the run {one_line(ledger.get('baseline_run'))}: {_WRITE}")
    if value["tree"] != ledger.get("base_tree"):
        return None, f"{_NO_PROOF}: the baseline evidence is of a different tree than base_tree: {_WRITE}"
    if value["command_sha"] != ledger.get("gate_command_sha"):
        return None, (f"{_NO_PROOF}: the baseline evidence is of a different gate command than gate_command_sha: "
                      f"{_WRITE}")
    return {"run_id": value["run"], "runner": value["runner"], "folder": value["folder"], "commit": value["commit"],
            "cases": tuple((case[0], case[1], case[2]) for case in value["tests"]),
            "others": tuple((run["id"], tuple((case[0], case[1]) for case in run["tests"]))
                            for run in value["runs"])}, ""


def _shape_problem(value: Mapping) -> str | None:
    """A short text for the first field of ``value`` that is not in the form of ``to_evidence``, else None."""
    unknown = sorted(set(value) - set(EVIDENCE_FIELDS), key=str)
    if unknown or set(value) != set(EVIDENCE_FIELDS):
        return "a field is not known" if unknown else "a field is missing"
    checks = (("schema", value["schema"] == EVIDENCE_SCHEMA and not isinstance(value["schema"], bool)),
              ("run", history.is_run_id(value["run"])),
              ("runner", value["runner"] is None or value["runner"] in RUNNERS),
              ("folder", value["folder"] is None or isinstance(value["folder"], str)),
              ("commit", is_hex(value["commit"])), ("tree", is_hex(value["tree"])),
              ("command_sha", isinstance(value["command_sha"], str)
               and bool(SHA256_RE.fullmatch(value["command_sha"]))),
              ("tests", _cases(value["tests"], 3)), ("runs", _runs(value["runs"])))
    return next((f"the field {name}" for name, ok in checks if not ok), None)


def _cases(value, width: int) -> bool:
    """True for a list of [test ID, state] (and file, text or null, when ``width`` is 3)."""
    return isinstance(value, list) and all(
        isinstance(case, list) and len(case) == width and has_text(case[0]) and case[1] in STATES
        and (width == 2 or case[2] is None or isinstance(case[2], str)) for case in value)


def _runs(value) -> bool:
    return isinstance(value, list) and all(
        isinstance(run, dict) and set(run) == set(OTHER_RUN_FIELDS) and history.is_run_id(run["id"])
        and _cases(run["tests"], 2) for run in value)
