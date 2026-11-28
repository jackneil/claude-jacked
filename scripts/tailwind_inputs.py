"""The digest of every input of jacked/data/web/css/tailwind.css.

scripts/build_css.sh writes this digest into the header of the CSS file, and
tests/unit/test_web_tailwind_build.py computes it again. A different digest
means that the committed CSS is older than its inputs.

The digest reads what the build reads:

- The bytes of the build scripts and of the Tailwind config. A config edit
  can change the CSS with no class change.
- The set of class-like words of the pages and the scripts under
  jacked/data/web (not the vendored scripts). The CLI makes CSS only from
  the words that it finds in these files. An edit that adds no new word and
  removes no last word cannot change the CSS. The set is one union for all
  the files, so a block that moves to another file keeps the digest.

A class-like word is a word that can be a Tailwind class. The rule keeps
more words than the CLI uses, never fewer: a new lowercase word changes the
digest, also in a comment. The rule removes only the words that cannot be a
class of this config: a name with a capital letter or an underscore
(camelCase, snake_case), the joined parts of a property chain
(el.dataset.ts), and a path or a URL (a word that starts with "/" or holds
"//"). A chunk with an arbitrary value, variant or property
(w-[3px], [&>*]:flex, [mask-type:alpha]) also stays whole.

Line endings are normalized, so a Windows checkout with CRLF files gives the
same digest. The module uses only the standard library, because
build_css.sh runs it with "python -I".

Usage: python scripts/tailwind_inputs.py <repository root>
"""

import hashlib
import re
import sys
from pathlib import Path

# The characters of a class with no brackets: w-1/2, py-1.5, !mt-0,
# md:hover:bg-red-900/30, from-10%, @container.
_BARE_WORD = re.compile(r"[A-Za-z0-9_\-:/.!%@]+")
# A dot that is not inside a decimal number (py-1.5 keeps its dot).
_CHAIN_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")
# The shapes of a class with brackets: an arbitrary value (w-[3px]), an
# arbitrary variant ([&>*]:flex, data-[open]:flex) and an arbitrary
# property ([mask-type:alpha]).
_BRACKET_CLASS = re.compile(r"-\[|\]:|\[[^\]\s]*:[^\]\s]*\]")
# A capital letter or an underscore: no class of this config has one, except
# in the name after a "/" (group/item).
_NAME_PART = re.compile(r"[A-Z_]")
_LOWER = re.compile(r"[a-z]")


def class_like_words(text):
    """The set of words in text that can be a Tailwind class.

    >>> sorted(class_like_words("el.className = 'flex py-1.5';"))
    ['el', 'flex', 'py-1.5']
    >>> "w-[3px]" in class_like_words("x = 'w-[3px]'")
    False
    >>> "'w-[3px]'" in class_like_words("x = 'w-[3px]'")
    True
    """
    words = set()
    for chunk in text.split():
        # The CLI never reads across white space, so a class with brackets
        # is inside one chunk: keep the chunk whole.
        if "[" in chunk and _BRACKET_CLASS.search(chunk):
            words.add(chunk)
        for run in _BARE_WORD.findall(chunk):
            # No class starts with "/" or holds "//": a path or a URL.
            if run.startswith("/") or "//" in run:
                continue
            for word in _CHAIN_DOT.split(run):
                if not _LOWER.search(word):
                    continue
                if _NAME_PART.search(word) and "/" not in word:
                    continue
                words.add(word)
    return words


def _build_paths(root):
    """The build scripts and the config: the digest reads their bytes."""
    root = Path(root)
    return [
        root / "scripts" / "build_css.sh",
        root / "scripts" / "tailwind_inputs.py",
        root / "jacked" / "data" / "web" / "tailwind.config.js",
    ]


def _content_paths(root):
    """The pages and the scripts that the CLI reads (the content of the config)."""
    web = Path(root) / "jacked" / "data" / "web"
    vendor = web / "js" / "vendor"
    scripts = (p for p in (web / "js").rglob("*.js") if vendor not in p.parents)
    return sorted({*web.glob("*.html"), *scripts})


def _text(path):
    return path.read_bytes().replace(b"\r\n", b"\n")


def input_digest(root):
    """The SHA-256 digest of the inputs.

    It holds the path and the digest of the bytes of each build file, then
    the sorted class-like words of all the pages and scripts.
    """
    root = Path(root)
    digest = hashlib.sha256()
    for path in _build_paths(root):
        digest.update(path.relative_to(root).as_posix().encode() + b"\n")
        digest.update(hashlib.sha256(_text(path)).hexdigest().encode() + b"\n")
    words = set()
    for path in _content_paths(root):
        words |= class_like_words(_text(path).decode("utf-8"))
    digest.update(b"class-like words\n")
    for word in sorted(words):
        digest.update(word.encode("utf-8") + b"\n")
    return digest.hexdigest()


if __name__ == "__main__":
    print(input_digest(sys.argv[1]))
