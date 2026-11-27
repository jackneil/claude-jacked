"""Find the private values of this machine in a text: the home path, the host name and the login.

A ledger, a proof patch and a report of ``/test-diet`` go into a pull
request. ``private_hits`` finds a value of this machine in such a text, and
``machine_values`` gives the values of this machine. No function prints a
value: a caller names the field, never the value.
"""

from __future__ import annotations

import getpass
import logging
import re
import socket
from pathlib import Path

logger = logging.getLogger(__name__)

_WORD_EDGE_BEFORE = r"(?<![A-Za-z0-9_])"
_WORD_EDGE_AFTER = r"(?![A-Za-z0-9_])"


def private_hits(text: str, *, host: str, login: str, home: str,
                 allowed: frozenset[str] = frozenset()) -> list[str]:
    """Return each private value that ``text`` holds. The match ignores case.

    The home path matches as text, with ``/`` or ``\\`` as the separator.
    The host name (the full name and its first part) matches as a whole
    word: the character before and the character after are not a letter, a
    digit or an underscore. A host word in ``allowed`` (lowercase) is a word
    that the text uses on purpose, for example the machine label "local":
    it is not a hit. The login matches only in a path (directly after ``/``
    or ``\\``) or directly before ``@``, and as a whole word. So a login
    that is a common word (a hosted runner logs in as "runner") is not a
    hit in prose.

    >>> private_hits("the local machine", host="local.lan", login="", home="/x", allowed=frozenset({"local"}))
    []
    >>> private_hits("made by jack.", host="box.lan", login="jack", home="/home/jack")
    []
    >>> private_hits("see /srv/jack/x and jack@box", host="h.lan", login="jack", home="/home/jack")
    ['jack']
    >>> private_hits("jacked", host="box.lan", login="jack", home="/home/jack")
    []
    """
    hits: list[str] = []
    lowered = text.lower()
    if home:
        forms = {home, home.replace("\\", "/"), home.replace("/", "\\")}
        if any(form.lower() in lowered for form in forms):
            hits.append(home)
    words = [host, host.split(".", 1)[0]] if host else []
    for word in words:
        if not word or word in hits or word.lower() in allowed:
            continue
        if re.search(_WORD_EDGE_BEFORE + re.escape(word) + _WORD_EDGE_AFTER, text, flags=re.IGNORECASE):
            hits.append(word)
    if login and login not in hits:
        in_path = r"(?<=[/\\])" + re.escape(login) + _WORD_EDGE_AFTER
        before_at = _WORD_EDGE_BEFORE + re.escape(login) + "@"
        if re.search(f"{in_path}|{before_at}", text, flags=re.IGNORECASE):
            hits.append(login)
    return hits


def machine_values() -> dict[str, str]:
    """Return the private values of this machine: ``host``, ``login`` and ``home``. Never print them.

    A value that the OS cannot give is the empty text, and ``private_hits``
    does not look for it.
    """
    values = {"host": "", "login": "", "home": ""}
    try:
        values["host"] = socket.gethostname()
    except OSError:
        logger.debug("machine_values: no host name", exc_info=True)
    try:
        values["login"] = getpass.getuser()
    except Exception:  # noqa: BLE001 -- getuser raises OSError or KeyError when no login is known
        logger.debug("machine_values: no login name", exc_info=True)
    try:
        values["home"] = str(Path.home())
    except (RuntimeError, KeyError, OSError):
        logger.debug("machine_values: no home folder", exc_info=True)
    return values
