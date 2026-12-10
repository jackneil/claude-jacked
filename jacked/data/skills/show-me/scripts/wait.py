"""Wait for the next Send of a local round: wait.py DIR --after N.

N is the round's handledLines from rounds.py (0 for a new round). The waiter
blocks until DIR/answers.log has more than N lines, checks that the newest
line is for this page's key and round (DIR/page.json, written by build.py),
then prints one ASCII JSON object: the line count, the checked choices, and
the free text in its own labelled block. Start it before opening the page.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import argparse  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
from typing import Callable  # noqa: E402

from answers import AnswerError, check, normalize  # noqa: E402


class WaitError(Exception):
    """A log line for another round, a broken line, or no answer in time."""


def _lines(log: Path) -> list[str]:
    """The non-blank lines of the log; none while it does not exist.

    >>> _lines(Path("no-such-folder/answers.log"))
    []
    """
    try:
        text = log.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [line for line in text.splitlines() if line.strip()]


def _record(line: str, key: str, round_: int) -> dict:
    """The parsed newest line, refused unless it is for this key and round."""
    try:
        record = json.loads(line)
    except ValueError:
        raise WaitError("the newest answers line is not JSON") from None
    if not isinstance(record, dict) or record.get("key") != key or record.get("round") != round_:
        raise WaitError(f"the newest answers line is not for {key} round {round_}")
    return record


def wait_for(log: Path, after: int, key: str, round_: int, *, sleep: Callable[[float], object] = time.sleep,
             interval: float = 0.5, timeout: float | None = None,
             clock: Callable[[], float] = time.monotonic) -> tuple[int, dict]:
    """(line count, newest record) once the log has more than ``after`` lines."""
    start = clock()
    while True:
        lines = _lines(log)
        if len(lines) > after:
            return len(lines), _record(lines[-1], key, round_)
        if timeout is not None and clock() - start > timeout:
            raise WaitError(f"no answer after {timeout:g} seconds")
        sleep(interval)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wait.py", description="Wait for the next Send of a local round.")
    parser.add_argument("folder", metavar="DIR", type=Path, help="the round's OUT_DIR")
    parser.add_argument("--after", metavar="N", type=int, default=0, help="the round's handledLines")
    parser.add_argument("--timeout", metavar="SECONDS", type=float, help="give up after this long")
    return parser


def main(argv: list[str] | None = None) -> int:
    """0 with the answers printed, 2 with the refusal on stderr."""
    args = _parser().parse_args(argv)
    try:
        page = json.loads((args.folder / "page.json").read_text(encoding="utf-8"))
        spec = page["schema"]
        count, record = wait_for(args.folder / "answers.log", args.after, spec["key"], spec["round"],
                                 timeout=args.timeout)
        result = {"lines": count, **check(spec, *normalize(record))}
    except (OSError, ValueError, KeyError, WaitError, AnswerError) as exc:
        print(f"show-me wait refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
