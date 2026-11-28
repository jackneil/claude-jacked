"""The ledger of /test-diet: load, save and verify the record of each proposed and applied test cut.

A run of /test-diet keeps its files in a run folder of the work tree
(``docs/test-diet/<date>-<slug>/``): ``ledger.json``, ``proofs/<key>.patch``
and the report. ``jacked tests ledger verify PATH`` calls ``verify_command``.
It gives exit 0 when the ledger is ready, and exit 1 with one line for each
problem.

The chain of trees is compared modulo the run folder: each write of the
ledger changes the tree, so only the files of the run (``ledger.json``,
``report.html`` and ``proofs/<row key>.patch``) may differ between two
links of the chain. Each other path counts as outside, a path in the run
folder too. The run folder must be ``docs/test-diet/<one plain name>``.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

from jacked.atomic_io import atomic_write_bytes
from jacked.testdiet import baseline, checkrecord, deadtarget, ledger_proofs, ledger_rows, privacy, tree
from jacked.testdiet.ledger_model import (  # noqa: F401 -- the public names of the ledger
    AREA_STATES,
    BATCH_FIELDS,
    BATCH_KEY_RE,
    CUT_KINDS,
    EVIDENCE,
    LEDGER_FIELDS,
    LEDGER_VERSION,
    LEDGER_WORDS,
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
    MissingObject,
    Problem,
    is_hex,
    is_link,
    is_run_file,
    is_run_folder,
    open_no_link,
    outside_paths,
    refuse_links,
    row_digest,
)
from jacked.testdiet.model import emit, error_text, one_line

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
    return parse_ledger(data)


def parse_ledger(data: bytes) -> dict:
    """The ledger in ``data``, with the rules of ``load_ledger``: ``LedgerError`` for bytes that are not a ledger.

    ``jacked tests ids`` reads the ledger of the after tree of a batch with it.

    >>> parse_ledger(b'{"rows": []}')
    {'rows': []}
    """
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
    work tree. The folder is found from the path as it is given. Each part
    of it below the top, or below the common git directory, must not be a
    link: a link raises ``LinkError``. The top itself gives ".".
    """
    top = Path(place.top)
    common = tree.common_dir(top)
    current = Path(os.path.abspath(place.ledger_dir))
    parts: list[str] = []
    linked = False
    # A part that is itself a link and reaches the top or the git directory does not end the walk: when an
    # ancestor matches too, that link is below the anchor. When no ancestor matches, the link is the way to
    # the top from above it (a linked clone folder), which is allowed.
    reached: tuple[bool, str, bool] | None = None
    while True:
        link = is_link(current)
        at_common, at_top = _same(current, common), _same(current, top)
        if at_common or at_top:
            # Each match raises when a part below it is a link, the part itself a link or not.
            if linked:
                raise LinkError(_LINKED)
            if not link:
                return None if at_common else "/".join(reversed(parts)) or "."
            if reached is None:
                reached = (at_common, "/".join(reversed(parts)) or ".", linked)
        linked = linked or link
        if current.parent == current:
            break
        parts.append(current.name)
        current = current.parent
    if reached is None:
        return None
    at_common, folder, linked_below = reached
    if linked_below:
        raise LinkError(_LINKED)
    return None if at_common else folder


_LINKED = "a folder on the way from the top of the work tree or the git directory to the ledger is a link"


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def outside_run_folder(place: LedgerPlace, expected: str, actual: str) -> list[str]:
    """The paths that differ between the trees ``expected`` and ``actual`` and are not files of the run.

    The files of the run are ``ledger.json``, ``report.html`` and
    ``proofs/<row key>.patch`` of the run folder ``docs/test-diet/<name>``.
    Each other path counts as outside, a path in the run folder too. A
    ledger outside the work tree, or in a folder that is not a run folder,
    has no run file. A tree that git cannot find raises ``TreeError``.
    """
    return outside_paths(Path(place.top), run_folder(place), expected, actual)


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
        if _history(check):
            return check.problems  # ruling 50: the checks below read the same store, so they add no new cause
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
    if check.folder is not None and not is_run_folder(check.folder):
        check.add(None, f"the ledger must be in a run folder docs/test-diet/<name> of the work tree, and "
                        f"{one_line(check.folder)} is not one")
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
    elif not outside and is_hex(check.final_tree):
        _head_link(check)


def _history(check: Check) -> bool:
    """Ruling 45: each batch, the last one too, against the check record that ids wrote when it passed it.

    So a row that is removed or edited after the last ids is refused: the
    ledger is a run file, so ruling 43 does not see it. True when the store
    of this clone holds no check record of the run (ruling 50): verify then
    gives that one line, because each later check reads the same store.
    """
    if not check.batches or check.folder is None:
        return False
    found = checkrecord.history_problems(check.ledger, check.batches, (Path(check.place.store), check.folder),
                                         max(check.batches))
    for problem in found:
        check.add(problem.row, problem.text)
    return len(found) == 1 and found[0].text == checkrecord.OTHER_CLONE.format(folder=one_line(check.folder))


def _head_link(check: Check) -> None:
    """Ruling 43: the tree of HEAD is the after tree of the last batch, modulo the run files.

    So a commit after the last ``jacked tests ids`` cannot change a test,
    or any other file, with no check. The ledger commit changes only run
    files, so it passes. A ledger with no batch entry ties HEAD to
    ``base_tree`` in the same way (R4-2): with no batch, no change of the
    work has a check, so a ledger cannot pass by having no entry.
    """
    last = max(check.batches) if check.batches else None
    final = check.final_tree
    expected = f"the after tree of batch {last}" if last is not None else "base_tree"
    head = tree.rev(check.place.top, "HEAD^{tree}")
    if head is None:
        check.add(None, f"HEAD names no commit, so ledger verify cannot check it against {expected}")
        return
    text, _ = link_problem(Path(check.place.top), check.folder, (final, head),
                           (f"{expected} ({final[:12]})", f"the tree of HEAD ({head[:12]})"))
    if text is None:
        return
    if last is not None:
        check.add(None, f"{text}: a commit after the last batch changed the work, so check that change in a "
                        "batch of its own (jacked tests ids)")
    else:
        check.add(None, f"{text}: the ledger has no batch, so no change of the work has a check; check each change "
                        "in a batch (jacked tests ids)")


def _entries(check: Check, raw: Mapping) -> dict[int, dict]:
    entries, problems = parse_batches(raw)
    for text in problems:
        check.add(None, text)
    return entries


def parse_batches(raw: Mapping) -> tuple[dict[int, dict], list[str]]:
    """The entries of the field batches by batch number, and the text of each problem of the field.

    The one parser of the field: ``ledger verify`` and ``jacked tests ids``
    call it. An entry holds exactly the tree before, the tree after and
    their refs. A key that is not a batch number, an entry of another shape
    and a gap in the numbers each give one text, and the entry is left out.

    >>> parse_batches({"1": {"before": "ab" * 20, "after": "cd" * 20, "before_ref": "r", "after_ref": "s"}})[1]
    []
    >>> parse_batches({"2": {"before": "x"}})[1]
    ['batch 2 is not an entry with the tree before, the tree after and their refs']
    """
    entries: dict[int, dict] = {}
    problems: list[str] = []
    for key, entry in raw.items():
        if not (isinstance(key, str) and BATCH_KEY_RE.fullmatch(key)):
            problems.append(f"the batch key {one_line(key)} is not a batch number")
            continue
        if not (isinstance(entry, Mapping) and set(entry) == set(BATCH_FIELDS) and is_hex(entry["before"])
                and is_hex(entry["after"]) and isinstance(entry["before_ref"], str)
                and isinstance(entry["after_ref"], str)):
            problems.append(f"batch {key} is not an entry with the tree before, the tree after and their refs")
            continue
        entries[int(key)] = dict(entry)
    if entries and sorted(entries) != list(range(1, max(entries) + 1)):
        problems.append("the batch numbers have a gap: a ledger has batch 1 to N with no number left out")
    return entries, problems


def _links(check: Check, base: str) -> None:
    """Each link: the before of batch 1 against base_tree, the before of batch N against the after of N-1."""
    previous, name = base, "base_tree"
    number = 1
    while number in check.batches:
        before = check.batches[number]["before"]
        text, read = link_problem(Path(check.place.top), check.folder, (previous, before),
                                  (name, f"the before tree of batch {number}"))
        if text is not None:
            check.add(None, text)
        if not read:
            return
        previous, name = check.batches[number]["after"], f"the after tree of batch {number}"
        number += 1


def link_problem(top: Path, folder: str, trees: tuple[str, str], names: tuple[str, str]) -> tuple[str | None, bool]:
    """One link of the chain: the tree ``trees[1]`` against the tree ``trees[0]``, modulo the run files of ``folder``.

    ``names`` are the names of the two trees in the line: ``ledger verify``
    and ``jacked tests ids`` call this one function. Return the problem
    (None when the two trees agree) and True when git read both trees.
    """
    expected, found = trees
    expected_name, subject = names
    try:
        diff = outside_paths(top, folder, expected, found)
    except MissingObject:
        return f"a tree of the chain is not in the repository ({subject} or {expected_name})", False
    if not diff:
        return None, True
    count = f"{len(diff)} path" + ("" if len(diff) == 1 else "s")
    return f"{subject} differs from {expected_name} outside the run files: {count}, such as {one_line(diff[0])}", True


def print_problems(problems: Sequence[Problem]) -> None:
    """Print each problem as one line on standard error: the row key first, when the problem has one.

    Each private value of this machine in a line (a test ID or a path that
    holds the home path, for example) prints as ``privacy.REDACTED``.
    """
    machine = privacy.machine_values()
    for problem in problems:
        line = f"{one_line(problem.row)}: {problem.text}" if problem.row is not None else problem.text
        emit(privacy.redact(line, machine, allowed=LEDGER_WORDS))


def verify_command(path: Path) -> int:
    """The body of ``jacked tests ledger verify PATH``: exit 0 when the ledger is ready, else exit 1.

    The work tree, the history store and the repository are those of the
    current folder. A ledger that cannot be read prints one line.
    """
    try:
        top = tree.work_tree_top(Path(os.getcwd()))
        given = Path(os.path.abspath(path))
        place = LedgerPlace(store=tree.store_dir(top), ledger_dir=given.parent, top=top)
        # The file read is the file in the checked folder, never a path that the OS resolves another way.
        ledger = load_ledger(place.ledger_dir / given.name)
    except (LedgerError, tree.TreeError, OSError) as exc:
        # git's error line can hold the home path: the line goes through the redaction of print_problems.
        print_problems([Problem(None, f"the ledger cannot be read: {error_text(exc)}")])
        return 1
    problems = verify_ledger(ledger, place)
    if problems:
        print_problems(problems)
        return 1
    count = len(ledger.get("rows") or [])
    emit(f"the ledger is ready: {count} row{'' if count == 1 else 's'}.")
    return 0
