"""The ledger of /test-diet: load, save and verify the record of each proposed and applied test cut.

A run of /test-diet keeps its files in a run folder of the work tree
(``docs/test-diet/<date>-<slug>/``): ``ledger.json``, ``proofs/<key>.patch``
and the report. ``jacked tests ledger verify PATH`` calls ``verify_command``.
It gives exit 0 when the ledger is ready, and exit 1 with one line for each
problem.

The chain of trees is compared modulo the run folder: each write of the
ledger changes the tree, so only the run folder may differ between two
links of the chain. "Inside" compares path parts, so ``docs/test-diet/ab``
is not inside ``docs/test-diet/a``.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

from jacked.atomic_io import atomic_write_bytes
from jacked.testdiet import baseline, deadtarget, ledger_proofs, ledger_rows, tree
from jacked.testdiet.ledger_model import (  # noqa: F401 -- the public names of the ledger
    AREA_STATES,
    BATCH_FIELDS,
    BATCH_KEY_RE,
    CUT_KINDS,
    EVIDENCE,
    LEDGER_FIELDS,
    LEDGER_VERSION,
    MARKS,
    METHODS,
    PROOF_FIELDS,
    RESULTS,
    ROW_FIELDS,
    SET_VERDICTS,
    STATUSES,
    Check,
    LedgerError,
    LedgerPlace,
    LinkError,
    Problem,
    is_hex,
    is_link,
    open_no_link,
    refuse_links,
    row_digest,
)
from jacked.testdiet.model import TreeId, emit, error_text, one_line

logger = logging.getLogger(__name__)


def load_ledger(path: Path) -> dict:
    """Read the ledger file ``path``. Raise ``LedgerError`` for a link, a file that is not JSON, or not an object.

    A key that a JSON object holds two times, and NaN or Infinity, are not
    JSON of a ledger. The OS errors of the read go up as they are.
    """
    path = Path(path)
    fd = open_no_link(path.parent, (path.name,))
    with os.fdopen(fd, "rb") as handle:
        data = handle.read()
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_no_twin_keys, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise LedgerError(f"the ledger is not valid JSON ({one_line(str(exc))[:200]})") from None
    if not isinstance(value, dict):
        raise LedgerError("the ledger is not a JSON object")
    return value


def _no_twin_keys(pairs: list[tuple[str, object]]) -> dict:
    found: dict = {}
    for key, value in pairs:
        if key in found:
            raise ValueError("a key is in one object two times")
        found[key] = value
    return found


def _no_constant(name: str):
    raise ValueError(f"{name} is not a JSON number")


def save_ledger(base: Path, parts: tuple[str, ...], ledger: Mapping) -> None:
    """Write ``ledger`` to ``base / parts`` atomically: sorted keys, one space of indent, ASCII, LF line ends.

    ``base`` is the anchor, as for ``open_no_link``: the top of the work
    tree, or the folder of a ledger outside it. Each part below ``base``
    (the folders and the file) must not be a link: a link raises
    ``LinkError``, and nothing is written. The temporary file is made in
    the checked folder and renamed over the file. The check runs again
    immediately before the rename. A folder that does not exist is made.
    """
    path = refuse_links(base, parts)

    def check_again() -> None:
        refuse_links(base, parts)

    text = json.dumps(ledger, indent=1, sort_keys=True, ensure_ascii=True)
    atomic_write_bytes(path, (text + "\n").encode("ascii"), new_file_mode=0o644, before_replace=check_again)


def run_folder(place: LedgerPlace) -> str | None:
    """The folder of the ledger relative to the top of the work tree, as a POSIX path, or None outside it.

    A ledger in the common git directory (the report mode) is outside the
    work tree. The folder is found from the path as it is given, and each
    part of it below the top must not be a link: a link raises
    ``LedgerError``. The top itself gives ".".
    """
    top = Path(place.top)
    common = tree.common_dir(top)
    current = Path(os.path.abspath(place.ledger_dir))
    parts: list[str] = []
    linked = False
    while True:
        if _same(current, common):
            return None
        if _same(current, top):
            if linked:
                raise LinkError("a folder on the way from the top of the work tree to the ledger is a link")
            return "/".join(reversed(parts)) or "."
        linked = linked or is_link(current)
        if current.parent == current:
            return None
        parts.append(current.name)
        current = current.parent


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def outside_run_folder(place: LedgerPlace, expected: str, actual: str) -> list[str]:
    """The paths that differ between the trees ``expected`` and ``actual`` and are outside the run folder.

    A tree that git cannot find raises ``TreeError``. A ledger outside the
    work tree has no run folder, so each changed path is outside it.
    """
    return _outside(Path(place.top), run_folder(place), expected, actual)


def _outside(top: Path, folder: str | None, expected: str, actual: str) -> list[str]:
    # changed_paths reads only the tree hash of a TreeId; a tree of the chain has no commit of its own here.
    paths = tree.changed_paths(top, TreeId(commit=expected, tree=expected, clean=True),
                               TreeId(commit=actual, tree=actual, clean=True))
    if folder is None or folder == ".":
        return paths
    return [p for p in paths if not (p == folder or p.startswith(folder + "/"))]


def verify_ledger(ledger, place: LedgerPlace) -> list[Problem]:
    """Return each problem of ``ledger`` at ``place``. An empty list means that the ledger is ready.

    It never raises: a check that cannot run is a problem too.
    """
    if not isinstance(ledger, Mapping):
        return [Problem(None, "the ledger is not a JSON object")]
    check = Check(ledger=ledger, place=place)
    try:
        ledger_rows.check_static(check, Path(place.top))
        _chain(check)
        baseline.check_baseline(check)
        deadtarget.check_dead_targets(check)
        ledger_proofs.check_proofs(check)
    except Exception as exc:  # noqa: BLE001 -- a check that cannot run makes the ledger not ready, never a traceback
        logger.debug("verify_ledger: a check stopped", exc_info=True)
        check.add(None, f"a check of the ledger stopped ({error_text(exc)}), so the ledger is not ready")
    return check.problems


def _chain(check: Check) -> None:
    """The run folder, the batch entries, the applied rows and each link of the chain modulo the run folder."""
    try:
        check.folder = run_folder(check.place)
    except LinkError as exc:
        check.add(None, f"the ledger cannot be checked: {exc}")
        return
    if check.folder == ".":
        check.add(None, "the ledger must be in a run folder below the top of the work tree, such as "
                        "docs/test-diet/<date>-<slug>")
    raw = check.ledger.get("batches")
    raw = raw if isinstance(raw, Mapping) else {}
    entries = _entries(check, raw)
    outside = check.folder is None
    if outside and raw:
        check.add(None, "the ledger is outside the work tree, so it can have no batch")
    for label, row in check.rows:
        if row["status"] != "applied":
            continue
        if outside:
            check.add(label, "the ledger is outside the work tree, so it can have no applied row")
        elif row.get("batch") is None:
            check.add(label, "the row is applied, and it has no batch")
        elif row["batch"] not in entries:
            check.add(label, f"the row is applied, but batch {row['batch']} has no entry")
    base = check.ledger.get("base_tree")
    check.batches = {} if outside else entries
    check.final_tree = entries[max(entries)]["after"] if check.batches else base
    if not is_hex(base):
        return
    if not outside:
        _links(check, base)
    if is_hex(check.final_tree) and tree.rev(check.place.top, f"{check.final_tree}^{{tree}}") is None:
        check.add(None, "the final tree of the chain is not in the repository")


def _entries(check: Check, raw: Mapping) -> dict[int, dict]:
    entries: dict[int, dict] = {}
    for key, entry in raw.items():
        if not (isinstance(key, str) and BATCH_KEY_RE.fullmatch(key)):
            check.add(None, f"the batch key {one_line(key)} is not a batch number")
            continue
        if not (isinstance(entry, Mapping) and set(entry) == set(BATCH_FIELDS) and is_hex(entry["before"])
                and is_hex(entry["after"]) and isinstance(entry["before_ref"], str)
                and isinstance(entry["after_ref"], str)):
            check.add(None, f"batch {key} is not an entry with the tree before, the tree after and their refs")
            continue
        entries[int(key)] = dict(entry)
    if entries and sorted(entries) != list(range(1, max(entries) + 1)):
        check.add(None, "the batch numbers have a gap: a ledger has batch 1 to N with no number left out")
    return entries


def _links(check: Check, base: str) -> None:
    """Each link: the before of batch 1 against base_tree, the before of batch N against the after of N-1."""
    previous, name = base, "base_tree"
    number = 1
    while number in check.batches:
        before = check.batches[number]["before"]
        try:
            diff = _outside(Path(check.place.top), check.folder, previous, before)
        except tree.TreeError:
            check.add(None, f"a tree of the chain is not in the repository (batch {number} or the tree before it)")
            return
        if diff:
            count = f"{len(diff)} path" + ("" if len(diff) == 1 else "s")
            check.add(None, f"the before tree of batch {number} differs from {name} outside the run folder: "
                            f"{count}, such as {one_line(diff[0])}")
        previous, name = check.batches[number]["after"], f"the after tree of batch {number}"
        number += 1


def print_problems(problems: Sequence[Problem]) -> None:
    """Print each problem as one line on standard error: the row key first, when the problem has one."""
    for problem in problems:
        emit(f"{one_line(problem.row)}: {problem.text}" if problem.row is not None else problem.text)


def verify_command(path: Path) -> int:
    """The body of ``jacked tests ledger verify PATH``: exit 0 when the ledger is ready, else exit 1.

    The work tree, the history store and the repository are those of the
    current folder. A ledger that cannot be read prints one line.
    """
    try:
        top = tree.work_tree_top(Path(os.getcwd()))
        place = LedgerPlace(store=tree.store_dir(top), ledger_dir=Path(os.path.abspath(path)).parent, top=top)
        ledger = load_ledger(Path(path))
    except (LedgerError, tree.TreeError, OSError) as exc:
        emit(f"the ledger cannot be read: {error_text(exc)}")
        return 1
    problems = verify_ledger(ledger, place)
    if problems:
        print_problems(problems)
        return 1
    count = len(ledger.get("rows") or [])
    emit(f"the ledger is ready: {count} row{'' if count == 1 else 's'}.")
    return 0
