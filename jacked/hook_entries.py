"""One settings.json entry for each jacked hook, event and matcher.

An installer that adds its entry when it finds none, and upgrades the first
one it finds, never removes the copies that an older installer left. Those
copies pile up: a machine had 8 tracker entries on each of four events and 7
``qa_suggest`` entries on Stop (#362), and Claude Code starts one process for
each entry it runs. ``upsert_entry`` keeps one entry and drops the others.

An entry belongs to a hook only when each of its handlers is a jacked-managed
command that names that hook. So a sibling jacked hook on the same event (the
tracker and ``qa_suggest`` both sit on Stop), a foreign hook, and an entry
that mixes a jacked handler with a foreign one are never touched.
"""

from __future__ import annotations

import re
from collections.abc import Callable


def names_hook(command: str, hook: str, is_managed: Callable[[str], bool]) -> bool:
    """True when ``command`` is a jacked-managed command of the hook ``hook``.

    ``is_managed`` is the jacked path test (``cli._is_jacked_managed_hook_path``).
    The name must be a whole word after ``_hook`` or in ``/hooks/<name>.py``.

    >>> managed = lambda c: "jacked" in c.lower()
    >>> names_hook('"C:/b/jacked.EXE" _hook session_account_tracker', "session_account_tracker", managed)
    True
    >>> names_hook('"C:/b/jacked.EXE" _hook qa_suggest', "session_account_tracker", managed)
    False
    >>> names_hook('python /x/jacked/data/hooks/qa_suggest.py', "qa_suggest", managed)
    True
    >>> names_hook('"/b/jacked" _hook qa_suggest_more', "qa_suggest", managed)
    False
    >>> names_hook('/home/me/qa_suggest.sh', "qa_suggest", managed)
    False
    """
    if not is_managed(command):
        return False
    text = command.replace("\\", "/").lower()
    pattern = rf"(?:_hook\s+|/hooks/){re.escape(hook.lower())}(?:\.py)?(?=$|[\s\"'])"
    return re.search(pattern, text) is not None


def _owned(entry: object, hook: str, matcher: str, is_managed: Callable[[str], bool], marker: str | None) -> bool:
    if not isinstance(entry, dict) or entry.get("matcher", "") != matcher:
        return False
    if marker and marker in str(entry):
        return True
    handlers = entry.get("hooks")
    if not isinstance(handlers, list) or not handlers:
        return False
    return all(isinstance(h, dict) and names_hook(str(h.get("command", "")), hook, is_managed) for h in handlers)


def _commands(entry: dict) -> list[str]:
    return [str(h.get("command", "")) for h in entry.get("hooks", []) if isinstance(h, dict)]


def upsert_entry(entries: list, new: dict, hook: str, is_managed: Callable[[str], bool],
                 marker: str | None = None) -> tuple[list, bool]:
    """Return (entries, changed) with exactly one entry of ``hook`` for the matcher of ``new``.

    The first owned entry keeps its place. It stays as it is when its
    commands are the commands of ``new``, so a key that the user added (a
    timeout) survives; else ``new`` replaces it. Each other owned entry is
    dropped. With no owned entry, ``new`` is appended. ``marker`` also claims
    an entry whose text holds it (an older layout).

    >>> managed = lambda c: "jacked" in c.lower()
    >>> mine = lambda cmd: {"matcher": "", "hooks": [{"type": "command", "command": cmd, "async": True}]}
    >>> qa = mine('"/b/jacked.exe" _hook qa_suggest')
    >>> foreign = {"matcher": "", "hooks": [{"type": "command", "command": "/usr/bin/notify"}]}
    >>> old = [mine('"/b/jacked.exe" _hook tracker'), qa, mine('"/b/jacked.EXE" _hook tracker'), foreign]
    >>> out, changed = upsert_entry(old, mine('"/b/jacked.EXE" _hook tracker'), "tracker", managed)
    >>> changed, [e["hooks"][0]["command"] for e in out]
    (True, ['"/b/jacked.EXE" _hook tracker', '"/b/jacked.exe" _hook qa_suggest', '/usr/bin/notify'])
    >>> upsert_entry(out, mine('"/b/jacked.EXE" _hook tracker'), "tracker", managed)[1]
    False
    >>> upsert_entry([foreign], mine('"/b/jacked" _hook tracker'), "tracker", managed)[0][-1] == mine('"/b/jacked" _hook tracker')
    True
    """
    matcher = new.get("matcher", "")
    owned = [i for i, entry in enumerate(entries) if _owned(entry, hook, matcher, is_managed, marker)]
    if not owned:
        return [*entries, new], True
    first = owned[0]
    keep = entries[first] if _commands(entries[first]) == _commands(new) else new
    drop = set(owned[1:])
    result = [keep if i == first else entry for i, entry in enumerate(entries) if i not in drop]
    return result, keep is not entries[first] or bool(drop)
