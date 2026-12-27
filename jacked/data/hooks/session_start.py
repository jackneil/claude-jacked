#!/usr/bin/env python3
"""The ONE SessionStart hook: every jacked session-start step, in a fixed order.

Claude Code runs each SessionStart hook ENTRY concurrently and concatenates the
entries' stdout in COMPLETION order. jacked used to register three separate
entries (session tracker, chain-of-command, memory recall), so the emitted
blocks landed in a RANDOM order per session (proven by byte-capture of real
requests). A shuffled preamble is a different prefix every time, which defeats
the inference-side prompt prefix cache. This module is the fix: one synchronous
entry that runs the steps sequentially in-process, so the preamble is
byte-identical from session to session.

Step order is FIXED -- do not reorder, the cache keys on these exact bytes:
  1. session-account tracker (silent; daemon thread, same as its own main())
  2. chain-of-command digest   -> text
  3. memory-vault recall brief -> text
  4. open work (GitHub issues) -> text (from a cache; changes with the queue)
  5. git reality block         -> text (changes with the repo, so after 2-4)
  6. load budget warnings      -> text (LAST: only when a file nears its cap)

Each step returns its text, and main() writes all of it once, inside ONE budget
(``OUTPUT_BUDGET``). Claude Code measures the stdout of a hook whole: over
10,000 characters, the model gets a 2,000-character preview and never sees the
rest (#403). When the full blocks are over the budget, a block of one line (a
notice, not a list) gets its room first, then the others in ``FIT_PRIORITY``
order, which is NOT the print order: a block that does not fit whole gets
smaller at a line boundary, or goes. The last line of the
output then names each such block: ``[trimmed: open work, git reality]``.

Each step is guarded on its own: a failure in one NEVER stops the ones after
it, and nothing here may crash a session start (every path exits 0). Steps 2
and 3 no-op quietly when their feature is off (the chain-of-command skill file
is absent / the memory vault is disabled), so this single entry stays correct
whatever the user has toggled. Step 4 reads the issue queue cache that the
jacked service writes; it starts no subprocess and makes no network call, and
it prints nothing when the cache is missing, so a machine that never had gh
adds zero bytes. When gh goes away, the service stops the refreshes, and a
cache that exists stays in use until it is 24 hours old. After that the step
prints one line with the date of the last refresh, but only when the refresher
itself stopped: an idle project has an old cache too. Step 5 does not depend on
the vault: it prints in every git work tree and prints nothing anywhere else,
so a session start outside a git repo adds zero bytes. Step 6 prints only when
a file that Claude Code loads at session start (MEMORY.md, a CLAUDE.md) is over
90% of its load cap, so a healthy machine gets zero bytes from it. It goes last
because its text changes whenever one of those files grows.
"""

import json
import logging
import os
import sys
import threading

logger = logging.getLogger(__name__)

# How long we wait on the tracker's DB write before moving on. Same bound the
# tracker's own main() uses -- the thread is a daemon, so a slow write is
# abandoned, never blocking the session past this.
TRACKER_JOIN_TIMEOUT = 2.0

#: The most characters of the full output, as ``_size`` counts them. Claude
#: Code replaces a hook output over 10,000 characters with a preview, and the
#: cap has no setting. The rest is a margin for what jacked cannot measure.
OUTPUT_BUDGET = 9_500

#: Who gets room first when the full blocks are over ``OUTPUT_BUDGET``, after
#: each block of one line. These are the labels of ``STEPS``; the print order
#: stays the ``STEPS`` order. The load budget comes before git: it is a few
#: short lines, and the git block can take all the room that a full memory
#: brief leaves.
FIT_PRIORITY = (
    "chain of command", "memory recall", "load budget", "git reality", "open work",
)

#: A block cut at a line keeps at least this many lines, else it goes whole.
#: The memory brief has a header of three lines (the group, the folder to
#: read, the data framing), and a load budget block with fewer lines has a
#: heading and a framing line but no warning.
MIN_CUT_LINES = 3


def _read_hook_input() -> dict | None:
    """Read the SessionStart payload from stdin ONCE. None when unusable.

    Empty or invalid stdin returns None and the whole hook stays silent, which
    mirrors ``session_account_tracker.main``.

    >>> callable(_read_hook_input)
    True
    """
    try:
        raw = sys.stdin.read()
        if not raw or not raw.strip():
            return None
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _start_session_tracker(data: dict) -> threading.Thread | None:
    """Step 1: record which account this session uses. Emits NOTHING.

    Starts the tracker's SessionStart work on a daemon thread and RETURNS the
    thread without joining it -- main() joins after the emitting steps, so the
    DB write overlaps the render work instead of blocking ahead of it. The old
    standalone entry was ``"async": true`` (Claude Code never waited on it);
    joining last keeps the observable wait at ~zero in the common case, with
    the same bounded worst case as the tracker's own main(). A payload without
    a session_id is skipped, the same guard the tracker's main() applies.
    """
    from jacked.data.hooks import session_account_tracker as tracker

    session_id = data.get("session_id", "")
    if not session_id:
        return None

    t = threading.Thread(
        target=tracker._handle_event,
        args=("SessionStart", session_id, data.get("cwd")),
        daemon=True,
    )
    t.start()
    return t


def _emit_chain_of_command(data: dict) -> str:
    """Step 2: the digest of the chain-of-command dispatch policy, or ""."""
    from jacked.data.hooks import chain_of_command_context

    return chain_of_command_context.render()


def _emit_memory_recall(data: dict) -> str:
    """Step 3: the group-scoped memory-vault brief, or ""."""
    from jacked.data.hooks import memory_recall

    return memory_recall.render(data)


def _emit_issue_queue(data: dict, **caps) -> str:
    """Step 4: the open GitHub issues of the session repo, or "".

    The block comes from the cache that the jacked service refreshes every 10
    minutes, so this step starts no subprocess (see
    ``jacked.data.hooks.issue_queue``). The cwd rule is the recall rule. A
    subagent session gets nothing, the same as the recall brief. ``caps`` goes
    to ``emit_issue_queue`` (see ``_smaller_issue_queue``).
    """
    if os.environ.get("CLAUDE_CODE_PARENT_SESSION_ID") or os.environ.get("CLAUDE_CODE_AGENT_TYPE"):
        return ""
    from jacked.data.hooks import git_reality, issue_queue

    return issue_queue.emit_issue_queue(git_reality.payload_cwd(data), **caps)


def _emit_git_reality(data: dict, **caps) -> str:
    """Step 5: the git reality block for the session cwd, or "".

    The cwd is the payload's ``cwd``, else the process cwd (the recall rule).
    Each git call is time-bounded, and the block itself never raises (see
    ``jacked.data.hooks.git_reality``). ``caps`` goes to ``emit_git_reality``
    (see ``_smaller_git_reality``).
    """
    from jacked.data.hooks import git_reality

    return git_reality.emit_git_reality(git_reality.payload_cwd(data), **caps)


def _emit_load_budget(data: dict) -> str:
    """Step 6 (LAST): a warning for each file Claude Code loads at session start
    that is over 90% of its load cap, or "".

    The cwd is the payload's ``cwd``, else the process cwd (the recall rule).
    A subagent session gets nothing, the same as the recall brief. The step
    only measures; it never edits a file (see ``jacked.memory.load_budget``).
    """
    if os.environ.get("CLAUDE_CODE_PARENT_SESSION_ID") or os.environ.get("CLAUDE_CODE_AGENT_TYPE"):
        return ""
    from jacked.memory import load_budget, vault

    cwd = str(data.get("cwd") or os.getcwd())
    return load_budget.render_block(load_budget.warnings(cwd, vault.jacked_home()))


# The emitting steps, in the order their output must appear. Order is the
# whole point of this module. The (silent) tracker step is not listed: main()
# starts it first and joins it last, so its DB write overlaps these renders.
STEPS = (
    ("chain of command", _emit_chain_of_command),
    ("memory recall", _emit_memory_recall),
    ("open work", _emit_issue_queue),
    ("git reality", _emit_git_reality),
    ("load budget", _emit_load_budget),
)


def _guarded(label, fn, *args):
    """Run one step; a failure is logged and NEVER stops the steps after it."""
    try:
        return fn(*args)
    except BaseException:  # noqa: BLE001 -- one bad step must not stop the rest
        logger.debug("session_start: %s step failed", label, exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# One budget for the whole output (#403)
# --------------------------------------------------------------------------- #

def _size(text: str) -> int:
    """The characters of ``text`` and its last newline, as Claude Code can count them.

    Claude Code sees the raw stdout in UTF-16 units. On Windows each newline
    arrives as CR LF, so a newline counts 2, and so does a character outside
    the Basic Multilingual Plane (an emoji).

    >>> _size("ab"), _size("a" + chr(10) + "b"), _size(chr(0x1F600))
    (4, 6, 4)
    """
    return sum(2 if ch == "\n" or ch > "\uffff" else 1 for ch in text) + 2


def _plain_room(text: str, room: int) -> int:
    """How many characters a smaller ``text`` can have, for a cap that counts
    each character once.

    A smaller block has no more newlines and emoji than ``text``: it loses a
    line for the marker line that it gets. So the room without the second
    count of each one is safe.

    >>> _plain_room("a" + chr(10) + "b", 100)
    97
    """
    return room - (_size(text) - len(text))


def _smaller_git_reality(data: dict, text: str, room: int) -> str:
    """The git block again, with a token cap for ``room``.

    This reads git a second time, so it runs once, and only when the block
    does not fit. ``jacked.memory.recall.estimate_tokens`` rounds down, so a
    text of N tokens can have the characters of almost N + 1.
    """
    from jacked.memory.recall import CHARS_PER_TOKEN

    return _emit_git_reality(data, token_cap=_plain_room(text, room) // CHARS_PER_TOKEN - 1)


def _smaller_issue_queue(data: dict, text: str, room: int) -> str:
    """The open work block again, with a byte cap for ``room``. A character has
    one byte or more, so the block has at most that many characters."""
    return _emit_issue_queue(data, max_bytes=_plain_room(text, room))


def _cut_lines(data: dict, text: str, room: int) -> str:
    """The first lines of ``text`` that fit in ``room`` with a marker line, or "".

    The marker is the one of the git block, and its count is exact. A memory
    note can hold a fenced block of its own. A cut inside it gets a closing
    fence, so the untrusted text of the blocks after it stays in their fences.

    >>> print(_cut_lines({}, "a\\nb\\nc\\nd\\ne", 34))
    a
    b
    c
    [trimmed: 2 more lines]
    >>> _cut_lines({}, "a\\nb\\nc\\nd\\ne", 33)
    ''
    >>> note = ["h1", "h2", "h3", "```", "c", "c", "c", "```", "t"]
    >>> print(_cut_lines({}, "\\n".join(note), 50))
    h1
    h2
    h3
    ```
    c
    ```
    [trimmed: 4 more lines]
    """
    from jacked.data.hooks.git_reality import _trim_marker
    from jacked.memory.sanitize import FENCE

    lines = text.split("\n")
    for kept in range(len(lines) - 1, MIN_CUT_LINES - 1, -1):
        is_open = sum(line.lstrip().startswith(FENCE) for line in lines[:kept]) % 2
        close = [FENCE] if is_open else []
        cut = "\n".join([*lines[:kept], *close, _trim_marker(len(lines) - kept)])
        if _size(cut) <= room:
            return cut
    return ""


#: How a block gets smaller. A block that is one fenced list has its own
#: renderer, which keeps the most useful lines and counts what it hides. Any
#: other block uses ``_cut_lines``, which closes a fence that a cut leaves open.
_SMALLER = {"git reality": _smaller_git_reality, "open work": _smaller_issue_queue}


def _fit_rank(label: str) -> int:
    """The place of a block in ``FIT_PRIORITY``. A label that is not in it comes last.

    >>> _fit_rank("chain of command"), _fit_rank("something else")
    (0, 5)
    """
    return FIT_PRIORITY.index(label) if label in FIT_PRIORITY else len(FIT_PRIORITY)


def _assemble(blocks: dict[str, str], data: dict) -> str:
    """The full output: the blocks in their own (print) order, inside ``OUTPUT_BUDGET``.

    Blocks that fit are printed as they are. Else the room for the last line
    is set apart first, and each block takes what it needs from the rest. A
    block of exactly one line is a notice, not a list (the open work step uses
    one to say that the refresher stopped), so these blocks come first. Then
    the others come in ``FIT_PRIORITY`` order. A block that is too large gets
    smaller or goes, and the blocks after it can still use the room that is
    left.

    >>> _assemble({"memory recall": "brief", "load budget": "warn"}, {})
    'brief\\nwarn\\n'
    >>> _assemble({"chain of command": "c" * 9_600, "memory recall": "m" * 9_600, "load budget": "warn"}, {})
    'warn\\n[trimmed: chain of command, memory recall]\\n'
    """
    lines = list(blocks.values())
    if sum(map(_size, lines)) > OUTPUT_BUDGET:  # so at least one block does not fit
        from jacked.memory.recall import _trim_marker

        kept, trimmed = dict(blocks), set()
        room = OUTPUT_BUDGET - _size(_trim_marker(list(blocks)))
        for label in sorted(blocks, key=lambda name: ("\n" in blocks[name], _fit_rank(name))):
            text = blocks[label]
            if _size(text) > room:
                trimmed.add(label)
                text = _guarded(label, _SMALLER.get(label, _cut_lines), data, text, room)
                if not text or _size(text) > room:
                    del kept[label]
                    continue
                kept[label] = text
            room -= _size(text)
        lines = [*kept.values(), _trim_marker([label for label in blocks if label in trimmed])]
    return "".join(f"{line}\n" for line in lines)


def _write(blocks: dict[str, str], data: dict) -> None:
    """Write the full output in ONE call.

    A character that stdout cannot encode becomes "?": one bad character in
    an issue title must not lose every block.
    """
    encoding = sys.stdout.encoding or "utf-8"
    sys.stdout.write(_assemble(blocks, data).encode(encoding, "replace").decode(encoding))


def main():
    """Run every jacked SessionStart step in order, from ONE stdin read.

    Silent on empty/invalid stdin. Every step is individually guarded, so a
    failing step is logged at debug level and the remaining steps still run.
    The steps return their text, and ``_write`` puts all of it on stdout once.
    The tracker thread starts first and is joined last (bounded), so the
    session start only ever waits on it when the DB write outlives the renders.

    >>> callable(main)
    True
    """
    data = _read_hook_input()
    if data is None:
        return

    tracker_thread = _guarded("session tracker", _start_session_tracker, data)
    blocks = {}
    for label, step in STEPS:
        text = _guarded(label, step, data)
        if text and isinstance(text, str):
            blocks[label] = text
    if blocks:
        _guarded("output", _write, blocks, data)
    if tracker_thread is not None:
        _guarded("session tracker join", tracker_thread.join, TRACKER_JOIN_TIMEOUT)


if __name__ == "__main__":
    main()
