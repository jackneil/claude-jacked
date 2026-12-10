"""Wait for the next Send of a local round: wait.py DIR --after N [--timeout SECONDS].

N is the round's handledLines from rounds.py (0 for a new round). The waiter
blocks until DIR/answers.log has more than N complete (newline-terminated)
lines, checks that the newest line is for this page's key and round
(DIR/page.json, written by build.py), then prints one ASCII JSON object: the
line count, the checked choices, and the free text in its own labelled
block. Start it before opening the page.

Exit 0 with the answers, 2 on a refusal, 3 `the page server is gone` (DIR/closed
exists, or DIR/server.json was there during this wait and is now missing),
4 `no answer yet` when --timeout elapses. An answer already in the log wins
over 3 and 4.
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


class NoAnswer(WaitError):
    """--timeout elapsed with no new Send."""


class ServerGone(WaitError):
    """The round was closed, or its page server stopped during this wait."""


def complete_lines(text: str) -> list[str]:
    """The non-blank newline-terminated lines; a trailing partial line is still being written.

    >>> complete_lines('{"a": 1}\\n\\n{"b": ')
    ['{"a": 1}']
    """
    return [line for line in text[: text.rfind("\n") + 1].split("\n") if line.strip()]


def _lines(log: Path) -> list[str]:
    """The complete lines of the log; none while it does not exist.

    >>> _lines(Path("no-such-folder/answers.log"))
    []
    """
    try:
        text = log.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return complete_lines(text)


def _record(line: str, key: str, round_: int) -> dict:
    """The parsed newest line, refused unless it is for this key and round."""
    try:
        record = json.loads(line)
    except ValueError:
        raise WaitError("the newest answers line is not JSON") from None
    if not isinstance(record, dict) or record.get("key") != key or record.get("round") != round_:
        raise WaitError(f"the newest answers line is not for {key} round {round_}")
    return record


def _gone(folder: Path, seen: bool) -> tuple[bool, bool]:
    """(server gone, server.json seen so far) for the round folder."""
    present = (folder / "server.json").exists()
    seen = seen or present
    return (folder / "closed").exists() or (seen and not present), seen


def wait_for(log: Path, after: int, key: str, round_: int, *, sleep: Callable[[float], object] = time.sleep,
             interval: float = 0.5, timeout: float | None = None,
             clock: Callable[[], float] = time.monotonic) -> tuple[int, dict]:
    """(line count, newest record) once the log has more than ``after`` lines.

    The folder state is read before the log, so a Send that landed just
    before the server went away is still returned.
    """
    start = clock()
    seen = False
    while True:
        gone, seen = _gone(log.parent, seen)
        lines = _lines(log)
        if len(lines) > after:
            return len(lines), _record(lines[-1], key, round_)
        if gone:
            closed = (log.parent / "closed").exists()
            raise ServerGone("the round is closed" if closed else "the page server is gone")
        if timeout is not None and clock() - start > timeout:
            raise NoAnswer("no answer yet")
        sleep(interval)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wait.py", description="Wait for the next Send of a local round.")
    parser.add_argument("folder", metavar="DIR", type=Path, help="the round's OUT_DIR")
    parser.add_argument("--after", metavar="N", type=int, default=0, help="the round's handledLines")
    parser.add_argument("--timeout", metavar="SECONDS", type=float, help="give up after this long (exit 4)")
    return parser


def main(argv: list[str] | None = None) -> int:
    """0 with the answers printed; 2 refused, 3 server gone, 4 timed out, each with its line on stderr."""
    args = _parser().parse_args(argv)
    try:
        page = json.loads((args.folder / "page.json").read_text(encoding="utf-8"))
        spec = page["schema"]
        count, record = wait_for(args.folder / "answers.log", args.after, spec["key"], spec["round"],
                                 timeout=args.timeout)
        result = {"lines": count, **check(spec, *normalize(record))}
    except ServerGone as exc:
        print(f"show-me wait: {exc}", file=sys.stderr)
        return 3
    except NoAnswer as exc:
        print(f"show-me wait: {exc}", file=sys.stderr)
        return 4
    except (OSError, ValueError, KeyError, WaitError, AnswerError) as exc:
        print(f"show-me wait refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
