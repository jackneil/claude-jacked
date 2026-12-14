"""The host words that a repository already publishes, so a run file may hold them.

The host name check of ``privacy`` refuses a run file that holds the host
name of this machine as a whole word. A gate machine named after the
product (a VM ``ppman`` for the repository whose units are
``ppman.service``) then refuses every baseline whose test IDs name a unit,
a package or a fixture of the product. A word that a file path of the base
tree holds is public already: the ledger and its evidence go into the same
repository, so they reveal nothing new by holding it.

The source is the base tree of the ledger, never HEAD: a branch under
review cannot make the host name public by adding a file. The rule applies
to the host words only. The login and the home path stay private.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from jacked.testdiet import privacy, tree, treefiles

logger = logging.getLogger(__name__)

_TREE_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def host_words(host: str) -> tuple[str, ...]:
    """The words of a host name that the check looks for: the full name and its first part, lowercase.

    >>> host_words("Box7.example.lan"), host_words("ppman"), host_words("")
    (('box7.example.lan', 'box7'), ('ppman',), ())
    """
    if not host:
        return ()
    return tuple(dict.fromkeys((host.lower(), host.split(".", 1)[0].lower())))


def words_in_paths(words: Iterable[str], paths: Iterable[str]) -> frozenset[str]:
    """Each of ``words`` that some path of ``paths`` holds as a whole word, ignoring case.

    A whole word is the rule of ``privacy.private_hits``: the character before
    and after is not a letter, a digit or an underscore.

    >>> paths = ["scripts/vm/ppman.service", "packages/hank-ppman-whiz/x.py", "tests/test_box7.py"]
    >>> sorted(words_in_paths(["ppman", "box7", "zed"], paths))
    ['ppman']
    """
    joined = "\n".join(paths)
    found = set()
    for word in words:
        pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])", re.IGNORECASE)
        if word and pattern.search(joined):
            found.add(word.lower())
    return frozenset(found)


@functools.lru_cache(maxsize=8)
def _public(top: str, base_tree: str, host: str) -> frozenset[str]:
    try:
        paths = treefiles.tree_entries(Path(top), base_tree)
    except (tree.TreeError, OSError):
        logger.debug("public_words: the base tree cannot be listed, so no host word is public", exc_info=True)
        return frozenset()
    return words_in_paths(host_words(host), paths)


def public_host_words(top: Path | str, base_tree: object, host: str) -> frozenset[str]:
    """The words of ``host`` that a file path of the tree ``base_tree`` holds, or none.

    A ``base_tree`` that is not a full tree hash, and a tree that git cannot
    list, give no word: the check stays strict.
    """
    if not (isinstance(base_tree, str) and _TREE_RE.fullmatch(base_tree)) or not host:
        return frozenset()
    return _public(str(Path(top)), base_tree, host)


def with_public(machine: privacy.Machine, top: Path | str, base_tree: object) -> privacy.Machine:
    """``machine`` with the host words that the base tree of the ledger publishes (``public_host_words``)."""
    public = public_host_words(top, base_tree, machine.host)
    return dataclasses.replace(machine, public=public) if public else machine


def check_machine(check) -> privacy.Machine:
    """The private values of a ``ledger_model.Check``: ``privacy.check_values`` of its scope, with public host words.

    A check with no place (a ledger read outside a work tree) or no ledger mapping has no base tree to read, so no
    host word is public.
    """
    machine = privacy.check_values(check.full_privacy)
    top, ledger = getattr(check.place, "top", None), check.ledger
    if top is None or not isinstance(ledger, Mapping):
        return machine
    return with_public(machine, top, ledger.get("base_tree"))
