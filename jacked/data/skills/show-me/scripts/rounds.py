"""The round record: ~/.claude/show-me/rounds.jsonl (SHOW_ME_HOME overrides the folder).

An append-only log of events, folded into the state of each round:

  add         --key K --round N --home local|passerjack --dir OUT_DIR
              [--item-id ID] [--session-id ID] [--server-pid P --server-port P]
  set-target  --key K --round N --target part:index.html|file:<id>
  handled     --key K --round N (--sent-at ISO | --lines N)
  rebind      OLD NEW             (the watcher restarted under a new session id)
  close       --key K --round N
  open        [--session-id ID]   (this folder's open rounds, one JSON line each)
  find        --item-id ID --target T --session-id ID   (exit 0 only for your own open round)
  is-new      --key K --round N (--sent-at ISO | --lines N)   (exit 0 only when newer)

A round is its folder (--cwd, default the current one), key and round. The
record holds no answers and no token.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import argparse  # noqa: E402
import datetime as dt  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
from typing import Iterable  # noqa: E402

ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")


def home_dir() -> Path:
    """The record's folder: SHOW_ME_HOME, else ~/.claude/show-me."""
    override = os.environ.get("SHOW_ME_HOME")
    return Path(override) if override else Path.home() / ".claude" / "show-me"


def log_path() -> Path:
    return home_dir() / "rounds.jsonl"


def same_folder(path: str) -> str:
    """A folder in one spelling, so two spellings of one folder match.

    >>> same_folder("x") == same_folder("./x")
    True
    """
    return os.path.normcase(str(Path(path).resolve()))


def sent_time(text: str) -> str:
    """A sent-at value: an ISO time as the page stamps it; anything else is refused.

    >>> sent_time("2026-12-10T10:00:00.000Z")
    '2026-12-10T10:00:00.000Z'
    >>> sent_time("null")
    Traceback (most recent call last):
    ...
    argparse.ArgumentTypeError: not a sent-at time: 'null' (a draft has none, so it is not an answer)
    """
    if not ISO_RE.fullmatch(text):
        raise argparse.ArgumentTypeError(f"not a sent-at time: {text!r} (a draft has none, so it is not an answer)")
    return text


def round_id(cwd: str, key: str, round_: int) -> tuple[str, str, int]:
    return (same_folder(cwd), key, int(round_))


def read_events() -> list[dict]:
    """Every event in the record, skipping lines that are not JSON objects."""
    try:
        text = log_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def append(event: dict) -> None:
    """Add one event, stamped with the time."""
    log_path().parent.mkdir(parents=True, exist_ok=True)
    event = {**event, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    with log_path().open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(event, ensure_ascii=True) + "\n")


def _apply(states: dict, event: dict) -> None:
    kind = event.get("event")
    if kind == "rebind":
        for state in states.values():
            if state["sessionId"] == event.get("from"):
                state["sessionId"] = event.get("to")
        return
    try:
        rid = round_id(event["cwd"], event["key"], event["round"])
    except (KeyError, TypeError, ValueError):
        return
    if kind == "add":
        states[rid] = {"key": event["key"], "round": rid[2], "home": event.get("home"),
                       "itemId": event.get("itemId"), "dir": event.get("dir"), "cwd": event["cwd"],
                       "sessionId": event.get("sessionId"), "server": event.get("server"),
                       "createdAt": event.get("at"), "target": None, "handledSentAt": None,
                       "handledLines": None, "closed": False}
    elif rid in states:
        _update(states[rid], kind, event)


def _update(state: dict, kind: str, event: dict) -> None:
    if kind == "set-target":
        state["target"] = event.get("target")
    elif kind == "close":
        state["closed"] = True
    elif kind == "handled" and event.get("handledSentAt"):
        state["handledSentAt"] = max(filter(None, [state["handledSentAt"], event["handledSentAt"]]))
    elif kind == "handled" and isinstance(event.get("handledLines"), int):
        state["handledLines"] = max(state["handledLines"] or 0, event["handledLines"])


def fold(events: Iterable[dict]) -> dict:
    """The current state of each round, keyed by (folder, key, round).

    >>> events = [{"event": "add", "cwd": ".", "key": "k", "round": 1, "sessionId": "s1"},
    ...           {"event": "handled", "cwd": ".", "key": "k", "round": 1, "handledLines": 2},
    ...           {"event": "rebind", "from": "s1", "to": "s2"}]
    >>> state = fold(events)[round_id(".", "k", 1)]
    >>> state["sessionId"], state["handledLines"], state["closed"]
    ('s2', 2, False)
    """
    states: dict = {}
    for event in events:
        _apply(states, event)
    return states


def is_new(state: dict, sent_at: str | None = None, lines: int | None = None) -> bool:
    """Whether a Send is newer than the one the round last handled.

    >>> is_new({"handledSentAt": "2026-12-10T10:00:00.000Z", "handledLines": None}, sent_at="2026-12-10T10:00:00.000Z")
    False
    >>> is_new({"handledSentAt": None, "handledLines": 1}, lines=2)
    True
    """
    if sent_at is not None:
        return bool(sent_at) and (state["handledSentAt"] is None or sent_at > state["handledSentAt"])
    return lines is not None and lines > (state["handledLines"] or 0)


def find(states: dict, item_id: str, target: str, session_id: str, cwd: str) -> dict | None:
    """The open round of this session and folder that a press on (item, target) is for."""
    folder = same_folder(cwd)
    for (where, _key, _round), state in states.items():
        if (not state["closed"] and where == folder and state["itemId"] == item_id
                and state["sessionId"] == session_id and state["target"] in (None, target)):
            return state
    return None


def _round_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--key", required=True)
    parser.add_argument("--round", required=True, type=int)
    parser.add_argument("--cwd", default=os.getcwd(), help="the session's folder (default: here)")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rounds.py", description="The /show-me round record.")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    _round_args(add)
    add.add_argument("--home", required=True, choices=("local", "passerjack"))
    add.add_argument("--dir", required=True)
    add.add_argument("--item-id")
    add.add_argument("--session-id")
    add.add_argument("--server-pid", type=int)
    add.add_argument("--server-port", type=int)
    for name in ("set-target", "close", "handled", "is-new"):
        cmd = sub.add_parser(name)
        _round_args(cmd)
        if name == "set-target":
            cmd.add_argument("--target", required=True)
        if name in ("handled", "is-new"):
            which = cmd.add_mutually_exclusive_group(required=True)
            which.add_argument("--sent-at", type=sent_time)
            which.add_argument("--lines", type=int)
    rebind = sub.add_parser("rebind")
    rebind.add_argument("old")
    rebind.add_argument("new")
    listing = sub.add_parser("open")
    listing.add_argument("--session-id")
    listing.add_argument("--cwd", default=os.getcwd())
    finder = sub.add_parser("find")
    for name in ("--item-id", "--target", "--session-id"):
        finder.add_argument(name, required=True)
    finder.add_argument("--cwd", default=os.getcwd())
    return parser


def _add(args: argparse.Namespace) -> dict:
    server = {"pid": args.server_pid, "port": args.server_port} if args.server_port else None
    return {"event": "add", "key": args.key, "round": args.round, "home": args.home, "itemId": args.item_id,
            "dir": args.dir, "cwd": args.cwd, "sessionId": args.session_id, "server": server}


def _known(args: argparse.Namespace) -> dict | None:
    return fold(read_events()).get(round_id(args.cwd, args.key, args.round))


def _run(args: argparse.Namespace) -> int:
    base = {"key": getattr(args, "key", None), "round": getattr(args, "round", None), "cwd": args.cwd}
    if args.command == "add":
        append(_add(args))
    elif args.command in ("set-target", "close", "handled", "is-new") and _known(args) is None:
        print(f"show-me rounds: no round {args.key} round {args.round} in {args.cwd}", file=sys.stderr)
        return 2
    elif args.command == "set-target":
        append({"event": "set-target", **base, "target": args.target})
    elif args.command == "close":
        append({"event": "close", **base})
    elif args.command == "handled":
        mark = {"handledSentAt": args.sent_at} if args.sent_at else {"handledLines": args.lines}
        append({"event": "handled", **base, **mark})
    elif args.command == "is-new":
        return 0 if is_new(_known(args), args.sent_at, args.lines) else 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """Exit 0 on success; find and is-new exit 1 for "no"; 2 for a refusal."""
    args = _parser().parse_args(argv)
    if args.command == "rebind":
        append({"event": "rebind", "from": args.old, "to": args.new})
        return 0
    if args.command == "open":
        for state in fold(read_events()).values():
            if not state["closed"] and same_folder(state["cwd"]) == same_folder(args.cwd) and (
                    args.session_id is None or state["sessionId"] == args.session_id):
                print(json.dumps(state, ensure_ascii=True))
        return 0
    if args.command == "find":
        state = find(fold(read_events()), args.item_id, args.target, args.session_id, args.cwd)
        if state is None:
            return 1
        print(json.dumps(state, ensure_ascii=True))
        return 0
    return _run(args)


if __name__ == "__main__":
    sys.exit(main())
