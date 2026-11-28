"""The test IDs of a test listing, in the form of ``ids.normalize``, so a listing and a report compare.

``jacked tests collect`` reads its list command with ``ids_from_listing``.
The listing command of each runner is in the table of ``jacked.testdiet.ids``.
The listing of nextest is its JSON listing (ruling 42): the text listing
omits each ``#[ignore]`` test, and the JSON listing marks it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from jacked.testdiet.ids import FILE_SEPARATORS
from jacked.testdiet.treelookup import relative_path
from jacked.testdiet.model import SCRIPT_FILE_RE, ListingError

#: The list command of nextest that collect reads (ruling 42).
NEXTEST_JSON_COMMAND = "cargo nextest list --message-format json"
_UNKNOWN_SHAPE = ("the nextest JSON listing has a shape that collect does not know: it needs rust-suites, each with "
                  "testcases and their filter-match")


class ListingFormError(ValueError):
    """A listing that is not in the form that collect reads (ruling 42). The message is one line, no listing text."""


#: A line of ``playwright test --list``: the file, the line and the column, then the titles. The separator is
#: ``FILE_SEPARATORS["playwright"]``, the one copy (R3-10, R3-14).
_PLAYWRIGHT_LOCATION = re.compile(r"^(?P<file>.+?):[0-9]+:[0-9]+(?P<rest>"
                                  + re.escape(FILE_SEPARATORS["playwright"]) + r".*)$")


def _listing_error(runner: str, line: str) -> bool:
    stripped = line.strip()
    if runner == "pytest":
        return bool(re.match(r"^(ERROR|E\s|=+ ERRORS =+$)", stripped)
                    or re.search(r"\d+ errors? (in|during)", stripped))
    if runner == "go":
        return bool(re.match(r"^(FAIL\b|#|go: |can't load package)", stripped))
    return bool(re.match(r"^(Error\b|FAIL\b|SyntaxError\b)", stripped))


def ids_from_listing(runner: str, text: str, *, root: Path) -> list[str]:
    """Return the test IDs of a listing, in the form of ``normalize``.

    The listing of jest names files only, and the listing of Go names the
    top-level tests only. An error line raises ``ListingError``, with the
    number of that line (from 1) in ``line``. The message never holds the
    text of the line.

    >>> ids_from_listing("pytest", "a.py::t\\n\\n1 test collected in 0.01s\\n", root=Path("."))
    ['a.py::t']
    """
    if runner == "nextest":
        return nextest_ids(text)
    ids: list[str] = []
    pending: list[str] = []
    first_pending = 0
    # pytest prints the IDs first; after the first blank line come the
    # summary and the errors. The reader looks for an error in each line.
    in_ids = True
    for number, line in enumerate(text.splitlines(), start=1):
        if _listing_error(runner, line):
            raise ListingError(f"the {runner} listing holds an error at line {number}", line=number)
        stripped = line.strip()
        if not stripped:
            in_ids = in_ids and not (runner == "pytest" and ids)
            continue
        if runner == "pytest":
            if in_ids and FILE_SEPARATORS["pytest"] in stripped:
                ids.append(stripped)
        elif runner == "vitest":
            head, sep, _ = stripped.partition(FILE_SEPARATORS["vitest"])
            if sep and SCRIPT_FILE_RE.search(head):
                ids.append(stripped)
        elif runner == "jest":
            rel = relative_path(stripped, root=root)
            if rel:
                ids.append(rel)
        elif runner == "playwright":
            match = _PLAYWRIGHT_LOCATION.match(stripped)
            if match:
                ids.append(match.group("file") + match.group("rest"))
        elif runner == "go":
            ok = re.match(r"^ok\s+(\S+)", stripped)
            if ok:
                ids.extend(f"{ok.group(1)}.{name}" for name in pending)
                pending = []
            elif re.fullmatch(r"(Test|Benchmark|Example|Fuzz)\w*", stripped):
                first_pending = first_pending if pending else number
                pending.append(stripped)
        else:
            ids.append(stripped)
    if pending:
        raise ListingError(f"the {runner} listing has test names with no package line, from line {first_pending}",
                           line=first_pending)
    return ids


def nextest_ids(text: str) -> list[str]:
    """The test IDs (``binary-id name``) of a JSON listing of nextest (ruling 42).

    It keeps each test whose ``filter-match`` is ``matches``, or ``mismatch``
    with the reason ``ignored``: an ``#[ignore]`` test is in the gate. A test
    with another mismatch reason is outside the gate. A text listing, and a
    JSON shape that the reader does not know, raise ``ListingFormError``. An
    empty listing (a build that failed prints to standard error) has no ID.

    >>> nextest_ids('{"rust-suites": {"c": {"testcases": {"t": {"filter-match": {"status": "matches"}}}}}}')
    ['c t']
    """
    stripped = text.strip()
    if not stripped:
        return []
    if not stripped.startswith("{"):
        raise ListingFormError("the nextest listing is not the JSON listing, which shows each #[ignore] test: give "
                               f"{NEXTEST_JSON_COMMAND}")
    try:
        data = json.loads(stripped)
    except ValueError:
        raise ListingFormError(_UNKNOWN_SHAPE) from None
    suites = data.get("rust-suites") if isinstance(data, dict) else None
    if not isinstance(suites, dict):
        raise ListingFormError(_UNKNOWN_SHAPE)
    found: list[str] = []
    for binary, suite in suites.items():
        cases = suite.get("testcases") if isinstance(suite, dict) else None
        if not isinstance(cases, dict):
            raise ListingFormError(_UNKNOWN_SHAPE)
        for name, case in cases.items():
            match = case.get("filter-match") if isinstance(case, dict) else None
            status = match.get("status") if isinstance(match, dict) else None
            if status not in ("matches", "mismatch") or (status == "mismatch"
                                                          and not isinstance(match.get("reason"), str)):
                raise ListingFormError(_UNKNOWN_SHAPE)  # never guess (ruling 42 c)
            if status == "matches" or match.get("reason") == "ignored":
                found.append(f"{binary} {name}")
    return found
