"""One settings.json entry for each jacked hook, event and matcher.

An installer that adds its entry when it finds none, and upgrades the first
one it finds, never removes the copies that an older installer left. Those
copies pile up: a machine had 8 tracker entries on each of four events and 7
``qa_suggest`` entries on Stop (#362), and Claude Code starts one process for
each entry it runs. ``upsert_entry`` keeps one entry and drops the others.

A handler belongs to a hook only when it is a jacked-managed command that
names that hook (or holds the hook's legacy marker). A sibling jacked hook on
the same event (the tracker and ``qa_suggest`` both sit on Stop) and a
foreign hook are never touched. In an entry that mixes a jacked handler with
a foreign one, only the jacked handler goes.
"""

from __future__ import annotations

import re

# Path markers identifying jacked-managed hook entries in settings.json.
# Anchored to tokens we actually write — won't match a user's unrelated
# script that happens to share a hook name.
HOOK_PATH_MARKERS = (
    # Package-relative hooks dir — location-INDEPENDENT so it matches the
    # bare-path command form ({python} <...>/jacked/data/hooks/<hook>.py) the
    # web API writes, wherever the package lives: site-packages, an editable
    # clone, a git worktree, or a renamed checkout. (Subsumes the older
    # /site-packages/... and /claude-jacked/... anchors, which missed any
    # checkout dir not named `claude-jacked` — e.g. a worktree — and let the
    # API-then-CLI install path append a DUPLICATE gatekeeper hook.) Still
    # anchored to our package layout, so it won't match a user's own
    # security_gatekeeper.py living outside a jacked/data/hooks/ directory.
    "/jacked/data/hooks/",
    "jacked\" _hook ",                      # shim form we write: "<path>/jacked" _hook <name>
    "jacked.exe\" _hook ",                  # same shim on Windows, where find_bin returns jacked.EXE
    "-m jacked _hook ",                     # fallback form (dev without PATH shim)
)


def is_managed_hook_path(command: str) -> bool:
    """True if this settings.json command value was installed by jacked.

    Anchored to path substrings we write — won't falsely match a user's
    own script named security_gatekeeper.py in an unrelated directory.
    Case-insensitive: the Windows shim is written as ``jacked.EXE``, and a
    case-sensitive match let every ``jacked install`` append one more
    SessionStart entry instead of collapsing the ones it already owned.

    >>> is_managed_hook_path('"/home/u/.local/bin/jacked" _hook session_start')
    True
    >>> is_managed_hook_path('"C:\\\\Users\\\\u\\\\.local\\\\bin\\\\jacked.EXE" _hook session_start')
    True
    >>> is_managed_hook_path("/usr/local/bin/my-own-startup.sh")
    False
    """
    if not command:
        return False
    lowered = command.lower()
    return any(marker in lowered for marker in HOOK_PATH_MARKERS)


def names_hook(command: str, hook: str) -> bool:
    """True when ``command`` is a jacked-managed command of the hook ``hook``.

    The name must be a whole word after ``_hook`` or in ``/hooks/<name>.py``.

    >>> names_hook('"C:/b/jacked.EXE" _hook session_account_tracker', "session_account_tracker")
    True
    >>> names_hook('"C:/b/jacked.EXE" _hook qa_suggest', "session_account_tracker")
    False
    >>> names_hook('python /x/jacked/data/hooks/qa_suggest.py', "qa_suggest")
    True
    >>> names_hook('"/b/jacked" _hook qa_suggest_more', "qa_suggest")
    False
    >>> names_hook('/home/me/qa_suggest.sh', "qa_suggest")
    False
    """
    if not is_managed_hook_path(command):
        return False
    text = command.replace("\\", "/").lower()
    pattern = rf"(?:_hook\s+|/hooks/){re.escape(hook.lower())}(?:\.py)?(?=$|[\s\"'])"
    return re.search(pattern, text) is not None


def _mine(handler: object, hook: str, marker: str | None) -> bool:
    if not isinstance(handler, dict):
        return False
    command = str(handler.get("command", ""))
    return names_hook(command, hook) or bool(marker and marker in command)


def _merge(entry: dict, new: dict) -> dict:
    """``new`` with the keys the user added to ``entry`` and to its handlers (a timeout) kept."""
    old = [h for h in entry.get("hooks", []) if isinstance(h, dict)]
    handlers = [{**(old[i] if i < len(old) else {}), **h} for i, h in enumerate(new.get("hooks", []))]
    return {**entry, **new, "hooks": handlers}


def drop_entries(entries: list, hook: str, marker: str | None = None) -> tuple[list, bool]:
    """Return (entries, changed) without any handler of ``hook``, whatever the matcher. An entry left empty goes.

    >>> mine = {"matcher": "Bash", "hooks": [{"command": '"/b/jacked" _hook gov'}]}
    >>> other = {"matcher": "Bash", "hooks": [{"command": "/x/gov.sh"}]}
    >>> mixed = {"matcher": "Bash", "hooks": [{"command": '"/b/jacked" _hook gov'}, {"command": "/x/mine"}]}
    >>> out, changed = drop_entries([mine, other, mixed], "gov")
    >>> changed, [[h["command"] for h in e["hooks"]] for e in out]
    (True, [['/x/gov.sh'], ['/x/mine']])
    """
    result, changed = [], False
    for entry in entries:
        handlers = entry.get("hooks") if isinstance(entry, dict) else None
        if not isinstance(handlers, list) or not any(_mine(h, hook, marker) for h in handlers):
            result.append(entry)
            continue
        changed = True
        rest = [h for h in handlers if not _mine(h, hook, marker)]
        if rest:
            result.append({**entry, "hooks": rest})
    return result, changed


def upsert_entry(entries: list, new: dict, hook: str, marker: str | None = None) -> tuple[list, bool]:
    """Return (entries, changed) with exactly one entry of ``hook`` for the matcher of ``new``.

    The first entry whose handlers all belong to the hook keeps its place and
    becomes ``new``, with the keys the user added kept. Each other such entry
    is dropped. A mixed entry loses only the hook's handlers. With no entry
    of the hook, ``new`` is appended. ``marker`` also claims a handler whose
    command holds it (an older layout).

    >>> mine = lambda cmd: {"matcher": "", "hooks": [{"type": "command", "command": cmd, "async": True}]}
    >>> qa = mine('"/b/jacked.exe" _hook qa_suggest')
    >>> foreign = {"matcher": "", "hooks": [{"type": "command", "command": "/usr/bin/notify"}]}
    >>> old = [mine('"/b/jacked.exe" _hook tracker'), qa, mine('"/b/jacked.EXE" _hook tracker'), foreign]
    >>> out, changed = upsert_entry(old, mine('"/b/jacked.EXE" _hook tracker'), "tracker")
    >>> changed, [e["hooks"][0]["command"] for e in out]
    (True, ['"/b/jacked.EXE" _hook tracker', '"/b/jacked.exe" _hook qa_suggest', '/usr/bin/notify'])
    >>> upsert_entry(out, mine('"/b/jacked.EXE" _hook tracker'), "tracker")[1]
    False
    >>> legacy = {"matcher": "", "hooks": [{"command": "python t.py # jacked-tracker"}, {"command": "/usr/bin/mine"}]}
    >>> out, _ = upsert_entry([legacy], mine('"/b/jacked" _hook tracker'), "tracker", "# jacked-tracker")
    >>> [[h["command"] for h in e["hooks"]] for e in out]
    [['/usr/bin/mine'], ['"/b/jacked" _hook tracker']]
    """
    matcher = new.get("matcher", "")
    result, changed, placed, moved = [], False, False, []
    for entry in entries:
        handlers = entry.get("hooks") if isinstance(entry, dict) and entry.get("matcher", "") == matcher else None
        ours = [h for h in handlers if _mine(h, hook, marker)] if isinstance(handlers, list) else []
        if not ours:
            result.append(entry)
            continue
        changed_here = True
        if len(ours) < len(handlers):
            result.append({**entry, "hooks": [h for h in handlers if not _mine(h, hook, marker)]})
            moved = moved or ours  # their keys (a timeout) go with them into the entry of their own
        elif not placed:
            merged = _merge(entry, new)
            changed_here = merged != entry
            result.append(merged)
            placed = True
        changed = changed or changed_here
    if not placed:
        result.append(_merge({"hooks": moved}, new))
        changed = True
    return result, changed
