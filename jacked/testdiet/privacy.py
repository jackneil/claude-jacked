"""Find the private values of this machine in a text: the home path, the host name and the login.

A ledger, a proof patch and a report of ``/test-diet`` go into a pull
request. ``private_hits`` finds a value of this machine in such a text,
``redact`` replaces each one with a fixed word, and ``machine_values`` gives
the values of this machine. No function prints a value: a caller names the
field, never the value.
"""

from __future__ import annotations

import getpass
import logging
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

_WORD_EDGE_BEFORE = r"(?<![A-Za-z0-9_])"
_WORD_EDGE_AFTER = r"(?![A-Za-z0-9_])"
#: The word that ``redact`` puts in place of each private value.
REDACTED = "(private value)"


@dataclass(frozen=True)
class Machine:
    """The private values of one machine. An empty value is not looked for.

    ``public`` holds the host words (lowercase) that the repository already
    publishes, so they are not a hit (``public_words.with_public``). It never
    applies to the login or the home path.
    """

    host: str
    login: str
    home: str
    public: frozenset[str] = field(default_factory=frozenset)


def _is_root(home: str) -> bool:
    """True when ``home`` is a file system root (``/``, ``C:\\``): each path holds it, so it is not looked for."""
    stripped = home.replace("\\", "/").rstrip("/")
    return stripped == "" or re.fullmatch(r"[A-Za-z]:", stripped) is not None


def _patterns(machine: Machine, allowed: frozenset[str]) -> list[tuple[str, re.Pattern]]:
    """Each private value of ``machine`` and the pattern that finds it, in the order of ``private_hits``."""
    found: list[tuple[str, re.Pattern]] = []
    home = machine.home
    if home and not _is_root(home):
        for form in sorted({home, home.replace("\\", "/"), home.replace("/", "\\")}, key=len, reverse=True):
            found.append((home, re.compile(re.escape(form), re.IGNORECASE)))
    host = machine.host
    for word in ([host, host.split(".", 1)[0]] if host else []):
        if word and word.lower() not in allowed and word.lower() not in machine.public:
            found.append((word, re.compile(_WORD_EDGE_BEFORE + re.escape(word) + _WORD_EDGE_AFTER, re.IGNORECASE)))
    login = machine.login
    if login:
        in_path = r"(?<=[/\\])" + re.escape(login) + _WORD_EDGE_AFTER
        before_at = _WORD_EDGE_BEFORE + re.escape(login) + "(?=@)"
        found.append((login, re.compile(f"{in_path}|{before_at}", re.IGNORECASE)))
    return found


def private_hits(text: str, machine: Machine, *, allowed: frozenset[str] = frozenset()) -> list[str]:
    """Return each private value of ``machine`` that ``text`` holds. The match ignores case.

    The home path matches as text, with ``/`` or ``\\`` as the separator. A
    home that is a file system root is not looked for. The host name (the
    full name and its first part) matches as a whole word: the character
    before and the character after are not a letter, a digit or an
    underscore. A host word in ``allowed`` (lowercase) is a word that the
    text uses on purpose, for example the machine label "local": it is not
    a hit. The login matches only in a path (directly after ``/`` or
    ``\\``) or directly before ``@``, and as a whole word. So a login that
    is a common word (a hosted runner logs in as "runner") is not a hit in
    prose.

    >>> box = Machine(host="box.lan", login="jack", home="/home/jack")
    >>> private_hits("the local machine", Machine("local.lan", "", "/x"), allowed=frozenset({"local"}))
    []
    >>> private_hits("made by jack.", box), private_hits("jacked", box)
    ([], [])
    >>> private_hits("see /srv/jack/x and jack@h", box)
    ['jack']

    A host word in ``machine.public`` is not a hit either; the login and the home path still are:

    >>> named = Machine(host="ppman", login="zed", home="/srv/zed", public=frozenset({"ppman"}))
    >>> private_hits("ppman.service, mail zed@h", named), private_hits("ppman.service in /srv/zed", named)
    (['zed'], ['/srv/zed', 'zed'])
    """
    hits: list[str] = []
    for value, pattern in _patterns(machine, allowed):
        if value not in hits and pattern.search(text):
            hits.append(value)
    return hits


def redact(text: str, machine: Machine, *, allowed: frozenset[str] = frozenset()) -> str:
    """Return ``text`` with each hit of ``private_hits`` replaced by ``REDACTED``.

    >>> redact("at /home/jack/x on box", Machine(host="box.lan", login="jack", home="/home/jack"))
    'at (private value)/x on (private value)'
    """
    for _, pattern in _patterns(machine, allowed):
        text = pattern.sub(REDACTED, text)
    return text


def check_values(full: bool) -> Machine:
    """The private values of a check: each value (``full``), or the home path and the host name only."""
    return machine_values() if full else verify_values()


def verify_values() -> Machine:
    """The private values that ``ledger verify`` looks for in a run file on another machine: the home path and the host.

    The full check (the login too) runs where a file is written, and at
    ``ledger verify`` on the machine that records the ledger (its history
    store holds the baseline run). Another machine (a CI runner, a clone with
    no store) can have the login of a test path: a hosted CI runner logs in
    as "runner", so a test folder named "runner" is not a hit there. The
    SHA-256 in the ledger finds a later edit of a file.
    """
    found = machine_values()
    return Machine(host=found.host, login="", home=found.home)


def machine_values() -> Machine:
    """Return the private values of this machine: the host, the login and the home. Never print them.

    A value that the OS cannot give is the empty text, and ``private_hits``
    does not look for it.
    """
    host = login = home = ""
    try:
        host = socket.gethostname()
    except OSError:
        logger.debug("machine_values: no host name", exc_info=True)
    try:
        login = getpass.getuser()
    except Exception:  # noqa: BLE001 -- getuser raises OSError or KeyError when no login is known
        logger.debug("machine_values: no login name", exc_info=True)
    try:
        home = str(Path.home())
    except (RuntimeError, KeyError, OSError):
        logger.debug("machine_values: no home folder", exc_info=True)
    return Machine(host=host, login=login, home=home)
