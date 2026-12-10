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

A round is its folder (--cwd, default the current one), key and round; the
folder and --dir are stored resolved. An add for a round that is already open
keeps its state when it comes from the same session and item (only its dir
and server change), and is refused for anyone else. close of a local round
also writes DIR/closed, which stops its page server. A find that matches
nothing says on stderr why the nearest round did not match. The record holds
no answers and no token.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import argparse  # noqa: E402
import datetime as dt  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
from typing import Iterable, NamedTuple  # noqa: E402

from answers import SENT_AT_RE, sent_at_time  # noqa: E402

ISO_RE = SENT_AT_RE
REFUSED_ADD = "round already open for another session"


class Press(NamedTuple):
    """A Send press on PasserJack: the item, the form target, the session and its folder."""

    item_id: str
    target: str
    session_id: str
    cwd: str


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
    """A sent-at value: the page's stamp, exactly (answers.SENT_AT_RE); anything else is refused.

    >>> sent_time("2026-12-10T10:00:00.000Z")
    '2026-12-10T10:00:00.000Z'
    >>> sent_time("null")
    Traceback (most recent call last):
    ...
    argparse.ArgumentTypeError: not a sent-at time: 'null' (a draft has none, so it is not an answer)
    """
    if sent_at_time(text) is None:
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
    if kind == "add" and rid in states and not states[rid]["closed"]:
        if same_owner(states[rid], event.get("sessionId"), event.get("itemId")):
            states[rid].update(dir=event.get("dir"), server=event.get("server"))
    elif kind == "add":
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


def same_owner(state: dict, session_id: str | None, item_id: str | None) -> bool:
    """Whether an add comes from the session and item that own an open round."""
    return state["sessionId"] == session_id and state["itemId"] == item_id


def fold(events: Iterable[dict]) -> dict:
    """The current state of each round, keyed by (folder, key, round).

    An add over an open round keeps its state for the same owner and is
    ignored for anyone else (the CLI refuses that add before it is written).

    >>> events = [{"event": "add", "cwd": ".", "key": "k", "round": 1, "sessionId": "s1"},
    ...           {"event": "handled", "cwd": ".", "key": "k", "round": 1, "handledLines": 2},
    ...           {"event": "rebind", "from": "s1", "to": "s2"},
    ...           {"event": "add", "cwd": ".", "key": "k", "round": 1, "sessionId": "s2", "dir": "d2"}]
    >>> state = fold(events)[round_id(".", "k", 1)]
    >>> state["sessionId"], state["handledLines"], state["closed"], state["dir"]
    ('s2', 2, False, 'd2')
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


def misses(state: dict, press: Press) -> list[str]:
    """Why one round is not the one a press is for, in a fixed order; [] when it is.

    >>> row = {"closed": False, "cwd": ".", "sessionId": "s", "target": None, "itemId": "i"}
    >>> misses(row, Press("i", "part:index.html", "s", ".")), misses(row, Press("j", "t", "z", "."))
    ([], ['another session', 'another item'])
    """
    checks = (("closed", state["closed"]),
              ("another folder", same_folder(state["cwd"]) != same_folder(press.cwd)),
              ("another session", state["sessionId"] != press.session_id),
              ("another target", state["target"] not in (None, press.target)),
              ("another item", state["itemId"] != press.item_id))
    return [reason for reason, failed in checks if failed]


def find(states: dict, press: Press) -> dict | None:
    """The open round of this session and folder that a press on (item, target) is for."""
    return next((state for state in states.values() if not misses(state, press)), None)


def miss_reason(states: dict, press: Press) -> str:
    """Why no round matched: the first miss of the round that missed fewest checks (the first such round).

    >>> miss_reason({}, Press("i", "t", "s", "."))
    'no row'
    """
    found = [misses(state, press) for state in states.values()]
    return min(found, key=len)[0] if found else "no row"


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


def _add_round(args: argparse.Namespace) -> int:
    """Add a round, or refresh the dir and server of your own open one; refuse anyone else's."""
    state = _known(args)
    if state is not None and not state["closed"] and not same_owner(state, args.session_id, args.item_id):
        print(f"show-me rounds: {REFUSED_ADD}", file=sys.stderr)
        return 2
    append(_add(args))
    return 0


def _mark_closed(state: dict) -> int:
    """Write DIR/closed for a local round whose folder exists, so its page server stops."""
    folder = Path(state["dir"]) if state.get("home") == "local" and state.get("dir") else None
    if folder is None or not folder.is_dir():
        return 0
    try:
        (folder / "closed").touch()
    except OSError as exc:
        print(f"show-me rounds: the round is closed in the record, but {folder / 'closed'} "
              f"could not be written, so its page server keeps running: {exc}", file=sys.stderr)
        return 2
    return 0


def _run(args: argparse.Namespace) -> int:
    base = {"key": args.key, "round": args.round, "cwd": args.cwd}
    state = _known(args)
    if state is None:
        print(f"show-me rounds: no round {args.key} round {args.round} in {args.cwd}", file=sys.stderr)
        return 2
    if args.command == "set-target":
        append({"event": "set-target", **base, "target": args.target})
    elif args.command == "close":
        append({"event": "close", **base})
        return _mark_closed(state)
    elif args.command == "handled":
        mark = {"handledSentAt": args.sent_at} if args.sent_at else {"handledLines": args.lines}
        append({"event": "handled", **base, **mark})
    elif args.command == "is-new":
        return 0 if is_new(state, args.sent_at, args.lines) else 1
    return 0


def _find(args: argparse.Namespace) -> int:
    """Print your own open round for a press; else say on stderr why the nearest round missed."""
    states = fold(read_events())
    press = Press(args.item_id, args.target, args.session_id, args.cwd)
    state = find(states, press)
    if state is None:
        print(f"show-me rounds: no open round for this press: {miss_reason(states, press)}", file=sys.stderr)
        return 1
    print(json.dumps(state, ensure_ascii=True))
    return 0


def _resolve(args: argparse.Namespace) -> argparse.Namespace:
    """The folder (and --dir) as written to the record: resolved now, not when it is read."""
    if getattr(args, "cwd", None):
        args.cwd = str(Path(args.cwd).resolve())
    if getattr(args, "dir", None):
        args.dir = str(Path(args.dir).resolve())
    return args


def main(argv: list[str] | None = None) -> int:
    """Exit 0 on success; find and is-new exit 1 for "no"; 2 for a refusal."""
    args = _resolve(_parser().parse_args(argv))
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
        return _find(args)
    if args.command == "add":
        return _add_round(args)
    return _run(args)


if __name__ == "__main__":
    sys.exit(main())
