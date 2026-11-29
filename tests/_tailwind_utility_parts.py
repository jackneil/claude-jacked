"""The Tailwind utility words of the dashboard scripts, for the class tests.

It reads the words of each string and template literal (the lexer is in
tests/_js_class_lexer.py) and finds a Tailwind utility that a run-time value
completes or joins, such as bg-${color}-500 or "text-" + tone. The Tailwind
CLI finds only whole words in the source, so such a utility gets no CSS.
tests/unit/test_web_tailwind_classes.py uses it.
"""

import re

from tests._js_class_lexer import Lexer


# The first word of a Tailwind utility ("text" in text-red-400, "max" in
# max-w-sm). The tests add every first word that the built CSS uses, so a root
# in use today is never missing from this list.
UTILITY_ROOTS = frozenset("""
    accent align animate appearance aspect auto backdrop basis bg blur border bottom box break
    brightness caret clear col columns content contrast cursor decoration delay divide drop
    duration ease end fill flex float font from gap grayscale grid grow h hue indent inset invert
    isolation items justify leading left line list m max mb me min mix ml mr ms mt mx my object
    opacity order origin outline overflow overscroll p pb pe pl place placeholder pointer pr ps pt
    px py resize right ring rotate rounded row saturate scale scroll select self sepia shadow
    shrink size skew snap space start stroke table text to top touch tracking transition
    translate underline via w whitespace will z
""".split())

# The colour names of the Tailwind palette, and the keywords that take a
# colour's place. A tail such as "-red-500" completes a root that a value
# supplies (${ok ? "bg" : "text"}-red-500).
PALETTE = frozenset("""
    slate gray zinc neutral stone red orange amber yellow lime green emerald teal cyan sky blue
    indigo violet purple fuchsia pink rose black white transparent current inherit
""".split())

# Variants that a class can carry (md:, hover:). The tests add every variant
# that the built CSS uses.
VARIANTS = frozenset("""
    sm md lg xl 2xl max-sm max-md max-lg max-xl max-2xl dark hover focus focus-within
    focus-visible active visited disabled enabled checked indeterminate required invalid
    placeholder-shown read-only open empty first last only odd even first-of-type last-of-type
    group-hover group-focus group-active peer-hover peer-focus peer-checked before after
    placeholder file marker selection backdrop motion-safe motion-reduce print rtl ltr
    portrait landscape
""".split())

# The characters that end a word of a literal: white space, quotes, markup,
# and the punctuation of a call or a list. Inside an open "[" only white
# space, quotes and markup end a word, so w-[calc(100%-${n}px)] stays whole.
_ALWAYS_SPLIT = set(" \t\r\n\"'`<>=;{}")
_CALL_SPLIT = set("(),")


def _words(literal):
    words, cur, depth = [], "", 0
    for ch in literal:
        if ch in _ALWAYS_SPLIT or (depth == 0 and ch in _CALL_SPLIT):
            if cur:
                words.append(cur)
            cur, depth = "", 0
            continue
        cur += ch
        if ch == "[":
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
    if cur:
        words.append(cur)
    return words


def bare_utility(word):
    """The utility of a word: no "!", no variants (bracketed too), and no
    leading "-" (one only: "--x" is a CSS custom property, not a utility)."""
    word = word.lstrip("!")
    depth, cut = 0, 0
    for i, ch in enumerate(word):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch == ":" and depth == 0:
            cut = i + 1
    word = word[cut:].lstrip("!")
    if word.startswith("--"):
        return word
    return word.removeprefix("-")


def _root(bare):
    return bare.split("-", 1)[0]


def _open_utility(word, roots):
    """True when the word is a utility that a value must finish.

    It ends in <root>- or <root>-[ (bg-, w-[), it ends in an opacity slash
    (bg-red-900/), or an arbitrary value is still open (w-[calc(100%-).
    """
    bare = bare_utility(word)
    if bare.startswith("--") or _root(bare) not in roots or "-" not in bare:
        return False
    if bare.endswith("-") or bare.endswith("-["):
        return True
    if bare.endswith("/") and "/" not in bare[:-1]:
        return True
    return bare.count("[") > bare.count("]")


_BRACKET_VARIANT = re.compile(r"(?:^|:)(?:[\w-]+-\[[^\]]*\]|\[&[^\]]*\]):$")


def _open_variant(word, variants):
    """True when the word ends in a variant and ":" (md:, hover:, data-[open]:),
    so that a value supplies the utility. A word such as "Error:" is not a
    variant."""
    if not word.endswith(":"):
        return False
    if _BRACKET_VARIANT.search(word):
        return True
    return word[:-1].rsplit(":", 1)[-1].lstrip("!") in variants


def _tail_pattern(palette):
    colours = "|".join(sorted(palette))
    return re.compile(
        r"^(?:-\d+(?:\.\d+)?(?:/\d+)?"            # -500, -0.5, -500/30
        r"|/\d+"                                  # /30
        r"|-\[[^\]]*\](?:/\d+)?"                  # -[3px]
        r"|-(?:" + colours + r")(?:-\d+)?(?:/\d+)?"  # -red-500, -white/10
        r")$"
    )


def _class_like(word, roots, classes):
    bare = bare_utility(word)
    return word in classes or bare in classes or _root(bare) in roots


def _literal_texts(text):
    """(text, joined_left) for every string literal and template chunk.

    joined_left is True when a run-time value sits right before the text: a
    "+" before a string, or a ${...} before a template chunk.
    """
    out = []
    stack = [Lexer(text).items()]
    while stack:
        level = stack.pop()
        for n, (kind, value) in enumerate(level):
            if kind == "tpl":
                stack.extend(value.exprs)
                for k, chunk in enumerate(value.chunks):
                    out.append((chunk, k > 0))
            elif kind == "str":
                before = level[n - 1][1] if n and level[n - 1][0] == "code" else ""
                out.append((value, bool(re.search(r"\+\s*$", before))))
    return out


def utility_parts(text, roots=UTILITY_ROOTS, variants=VARIANTS, palette=PALETTE, classes=frozenset()):
    """Every literal word that only a run-time value can make into a utility.

    The rule reads each word of each string literal and template chunk alone,
    so a template, "+", concat, join(""), and += all give the same words. It
    flags a word that:

    - ends in a utility root and "-" or "-[" ("bg-", "w-[", "hover:bg-",
      "-mt-", "data-[open]:bg-"),
    - ends in an opacity slash ("bg-red-900/"),
    - leaves an arbitrary value open ("w-[calc(100%-"),
    - ends in a variant and ":" ("md:", "hover:", "data-[open]:") at the
      very end of its literal, where a value must follow,
    - starts a literal right after a value with a whole utility tail ("-500",
      "/30", "-[3px]", "-red-500"), when every other word of that literal
      looks like a class. So "${h}-24h" and "${used}/5 checks" pass.

    A word that starts with "--" is a CSS custom property and is not read.

    Known limits of a per-word rule. It does not see:

    - parts joined by a separator that is not in any literal word:
      ['text', c, '400'].join('-');
    - a "-" that a value adds before a whole class: `${neg ? '-' : ''}mt-4`;
    - a root and its tail that both come from values: `${root}-${tail}`.
    """
    tail = _tail_pattern(palette)
    found = []
    for literal, joined_left in _literal_texts(text):
        words = _words(literal)
        for i, word in enumerate(words):
            # A built variant ends its literal: the value follows it at once
            # (md:${cls}). Prose such as "made active: " goes on after it.
            ends_literal = i == len(words) - 1 and literal.endswith(word)
            if _open_utility(word, roots) or (ends_literal and _open_variant(word, variants)):
                found.append(word)
            elif (i == 0 and joined_left and not literal[:1].isspace() and tail.match(word)
                  and all(_class_like(w, roots, classes) for w in words[1:])):
                found.append(word)
    return found
