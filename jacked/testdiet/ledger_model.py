"""The fields, the fixed values and the shared types of the /test-diet ledger.

``jacked.testdiet.ledger`` re-exports each name. The other ledger modules
import them from here, so no module imports ``ledger`` back.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from jacked.regular_file import NotRegularFileError
from jacked.testdiet import model, privacy
from jacked.testdiet.record import LOCAL

#: The version of the ledger format that ``ledger verify`` reads.
LEDGER_VERSION = 1
MARKS = ("retain", "fix", "consolidate", "delete", "speed", "tier")
#: The kinds of a cut. Not ``model.KINDS`` (the ``--kind`` of a run).
CUT_KINDS = ("dead-target", "the-past", "shape", "duplicate", "covered", "test")
STATUSES = ("planned", "applied", "proposed")
METHODS = ("defect", "refactor", "unskip")
EVIDENCE = ("detects", "callers", "remaining_proof", "history", "dead_code", "risk", "validate")
SET_VERDICTS = ("checkout-state", "known-failure", "real-guard", "brittle")
AREA_STATES = ("open", "done")
#: The values of a proof result (``subject``, ``keeper``, ``after``, ``rest``), or null.
RESULTS = ("failed", "passed")
#: The marks that remove a test from the tree.
CUTS = ("delete", "consolidate")
#: The marks whose rows need the baseline.
BASELINE_MARKS = ("delete", "consolidate", "speed", "fix")
#: The marks whose proof holds ``commits`` (the subject and the after commit of the chain), not ``commit``.
CHAIN_PROOF_MARKS = ("speed", "fix", "consolidate")

LEDGER_FIELDS = ("version", "scope", "base_tree", "gate_command_sha", "baseline_run", "id_command_sha",
                 "coverage", "areas", "failing_sets", "batches", "rows")
ROW_FIELDS = ("key", "id", "mark", "kind", "area", "batch", "status", *EVIDENCE, "dead_target", "keeper",
              "renamed_to", "protected", "proof", "tier_runner", "tier_cadence")
PROOF_FIELDS = ("method", "patch", "patch_sha", "row_digest", "commit", "commits", "blobs", "subject",
                "keeper", "after", "rest", "ran_at")
BATCH_FIELDS = ("before", "after", "before_ref", "after_ref")
BLOB_NAMES = ("subject", "keeper", "after")
#: The fields of a row that ``row_digest`` reads: the claim of the row.
DIGEST_FIELDS = ("id", "mark", "kind", "keeper", "renamed_to", "dead_target")

KEY_RE = re.compile(r"R[0-9]{3,}")
BATCH_KEY_RE = re.compile(r"[1-9][0-9]*")
HEX_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

#: The words that a ledger holds by itself. A host whose name is such a word is not a hit.
LEDGER_WORDS = frozenset(word.lower() for word in (
    LOCAL, *model.KINDS, *model.VERDICTS, *model.RUNNERS, *model.STATES, *MARKS, *CUT_KINDS, *STATUSES,
    *METHODS, *SET_VERDICTS, *AREA_STATES, *LEDGER_FIELDS, *ROW_FIELDS, *PROOF_FIELDS, *BATCH_FIELDS,
    "skip", "jacked", "tests", "gate", "junit"))


class LedgerError(ValueError):
    """A ledger file cannot be read or written: a link, a file that is not JSON, or not an object."""


class LinkError(LedgerError):
    """A path that the ledger reads or writes has a part that is a link."""


@dataclass(frozen=True)
class Problem:
    """One reason why a ledger is not ready. ``row`` is the key of the row, or None for the ledger."""

    row: str | None
    text: str


@dataclass(frozen=True)
class LedgerPlace:
    """Where a ledger is: the history store, the folder of ``ledger.json``, and the top of the work tree."""

    store: Path
    ledger_dir: Path
    top: Path


@dataclass
class Check:
    """The state of one ``verify_ledger``: what each check reads, and the problems so far.

    ``rows`` holds each row whose fields have the right types, with its
    label. ``batches`` maps each batch number whose entry is valid to its
    entry. ``final_tree`` is the after of the last batch, or ``base_tree``.
    ``baseline`` is the ``Baseline`` when the baseline proves the base tree.
    """

    ledger: Mapping
    place: LedgerPlace
    rows: list[tuple[str, dict]] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    folder: str | None = None
    batches: dict[int, dict] = field(default_factory=dict)
    final_tree: str | None = None
    baseline: object | None = None

    def add(self, row: str | None, text: str) -> None:
        self.problems.append(Problem(row, text))


def row_digest(row: Mapping) -> str:
    """The SHA-256 of the claim of ``row``: its id, mark, kind, keeper, renamed_to and dead_target.

    A missing field is null, and a missing ``renamed_to`` is an empty list.
    A proof holds this digest, so an edit of the claim makes the proof stale.

    >>> row_digest({"id": "t", "mark": "delete"}) == row_digest({"id": "t", "mark": "delete", "renamed_to": []})
    True
    """
    claim = {name: row.get(name) for name in DIGEST_FIELDS}
    if claim["renamed_to"] is None:
        claim["renamed_to"] = []
    text = json.dumps(claim, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def has_text(value) -> bool:
    """True when ``value`` is a string that holds more than white space."""
    return isinstance(value, str) and bool(value.strip())


def is_hex(value) -> bool:
    """True when ``value`` is a git object name: 40 or 64 lowercase hex characters."""
    return isinstance(value, str) and HEX_RE.fullmatch(value) is not None


def file_of(test_id: str) -> str:
    """The file part of a test ID: the text before the first ``::``."""
    return test_id.split("::", 1)[0]


def private_fields(value, machine: Mapping[str, str]) -> bool:
    """True when a string in ``value`` (a dict key too) holds a private value of ``machine``.

    ``machine`` is ``privacy.machine_values()``, read one time by the caller.
    """
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if privacy.private_hits(item, host=machine["host"], login=machine["login"], home=machine["home"],
                                    allowed=LEDGER_WORDS):
                return True
        elif isinstance(item, Mapping):
            stack += [*item.keys(), *item.values()]
        elif isinstance(item, (list, tuple)):
            stack += list(item)
    return False


def is_link(path) -> bool:
    """True when ``path`` itself is a symbolic link or a Windows junction. A missing path is not a link."""
    try:
        if stat.S_ISLNK(os.lstat(path).st_mode):
            return True
    except FileNotFoundError:
        return False
    junction = getattr(os.path, "isjunction", None)  # Python 3.12 and later
    return bool(junction and junction(path))


def refuse_links(base: Path, parts: tuple[str, ...]) -> Path:
    """Return ``base / parts``. Raise ``LinkError`` when a part below ``base`` is a link, or is not one plain name.

    ``base`` is the anchor: a link above it or at it (for example ``/tmp``
    on macOS, or a linked home folder) is allowed. A part that does not
    exist is not a link.
    """
    path = Path(base)
    if not parts:
        raise LinkError("the path has no name below its anchor")
    for part in parts:
        if not isinstance(part, str) or part in ("", ".", "..") or any(ch in part for ch in "/\\:\0"):
            raise LinkError("a part of the path is not one plain name")
        path = path / part
        if is_link(path):
            raise LinkError("a part of the path is a link")
    return path


def open_no_link(base: Path, parts: tuple[str, ...]) -> int:
    """Open ``base / parts`` read-only and return the descriptor. Each part below ``base`` must not be a link.

    A part that is a link raises ``LinkError``. A missing part raises
    ``FileNotFoundError``. A file that is not a regular file raises
    ``NotRegularFileError``. The open uses ``O_NOFOLLOW`` where the OS has it,
    and the opened file must be the file that ``lstat`` saw. The caller
    closes the descriptor.
    """
    path = refuse_links(base, parts)
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise NotRegularFileError("the path is not a regular file")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_BINARY", 0))
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise LinkError("the file changed between the check and the open")
    except BaseException:
        os.close(fd)
        raise
    return fd
