"""The test IDs of a test listing, in the form of ``ids.normalize``, so a listing and a report compare.

``jacked tests collect`` reads its list command with ``ids_from_listing``.
The listing command of each runner is in the table of ``jacked.testdiet.ids``.
"""

from __future__ import annotations

import re
from pathlib import Path

from jacked.testdiet.ids import relative_path
from jacked.testdiet.model import SCRIPT_FILE_RE, ListingError

#: A line of ``playwright test --list``: the file, the line and the column, then the titles.
_PLAYWRIGHT_LOCATION = re.compile(r"^(?P<file>.+?):[0-9]+:[0-9]+(?P<rest> › .*)$")


def _listing_error(runner: str, line: str) -> bool:
    stripped = line.strip()
    if runner == "pytest":
        return bool(re.match(r"^(ERROR|E\s|=+ ERRORS =+$)", stripped)
                    or re.search(r"\d+ errors? (in|during)", stripped))
    if runner == "go":
        return bool(re.match(r"^(FAIL\b|#|go: |can't load package)", stripped))
    if runner == "nextest":
        return bool(re.match(r"^error(\[|:)", stripped))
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
            if in_ids and "::" in stripped:
                ids.append(stripped)
        elif runner == "vitest":
            head, sep, _ = stripped.partition(" > ")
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
        elif runner == "nextest":
            if re.fullmatch(r"\S+ \S+", stripped):
                ids.append(stripped)
        else:
            ids.append(stripped)
    if pending:
        raise ListingError(f"the {runner} listing has test names with no package line, from line {first_pending}",
                           line=first_pending)
    return ids
