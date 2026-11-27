"""A small JS lexer for the class tests of the dashboard (Tailwind build).

It splits JS source into code, string literals and template literals, and
reads class tokens out of class contexts: class="..." attributes in literals,
className assignments, classList calls and setAttribute('class', ...). A token
that a run-time value completes ("provider-" + name) is not a whole class: it
goes to GLUED_PARTS, with "*" where the value joins it.
"""

import re

# ---------------------------------------------------------------------------
# A small JS lexer: string literals and template literals, with their nesting
# ---------------------------------------------------------------------------

GLUE = "\x01"  # Marks a place where a run-time value joins the text.


class _Template:
    """A template literal: static chunks, with an expression between each pair."""

    def __init__(self):
        self.chunks = [""]
        self.exprs = []


class Lexer:
    """Split JS source into code, string literals and template literals.

    It skips comments and regular expression literals, so an apostrophe in a
    comment does not open a string.
    """

    _REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^")

    def __init__(self, text):
        self.text = text
        self.i = 0

    def items(self, stop=None):
        """Return (kind, value) items until the closing brace of a ${...}."""
        out = []
        depth = 0
        code = []
        text = self.text

        def flush():
            if code:
                out.append(("code", "".join(code)))
                code.clear()

        while self.i < len(text):
            c = text[self.i]
            nxt = text[self.i + 1] if self.i + 1 < len(text) else ""
            if c == "/" and nxt == "/":
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
                continue
            if c == "/" and nxt == "*":
                end = text.find("*/", self.i + 2)
                self.i = len(text) if end < 0 else end + 2
                continue
            if c == "/" and self._regex_allowed(code, out):
                self._skip_regex()
                code.append(" ")
                continue
            if c in "'\"":
                flush()
                out.append(("str", self._quoted(c)))
                continue
            if c == "`":
                flush()
                out.append(("tpl", self._template()))
                continue
            if stop and c == "{":
                depth += 1
            if stop and c == "}":
                if depth == 0:
                    self.i += 1
                    flush()
                    return out
                depth -= 1
            code.append(c)
            self.i += 1
        flush()
        return out

    def _regex_allowed(self, code, out):
        before = "".join(code).rstrip()
        if not before:
            return not out or out[-1][0] == "code"
        if re.search(r"(?:^|[^\w$])(?:return|typeof|case|in|of)$", before):
            return True
        return before[-1] in self._REGEX_BEFORE

    def _skip_regex(self):
        text = self.text
        self.i += 1
        in_class = False
        while self.i < len(text) and text[self.i] != "\n":
            c = text[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == "[":
                in_class = True
            elif c == "]":
                in_class = False
            elif c == "/" and not in_class:
                self.i += 1
                break
            self.i += 1
        while self.i < len(text) and (text[self.i].isalpha()):
            self.i += 1

    def _quoted(self, quote):
        text = self.text
        self.i += 1
        buf = []
        while self.i < len(text):
            c = text[self.i]
            if c == "\\":
                buf.append(text[self.i + 1 : self.i + 2])
                self.i += 2
                continue
            if c == quote or c == "\n":
                self.i += 1
                break
            buf.append(c)
            self.i += 1
        return "".join(buf)

    def _template(self):
        text = self.text
        tpl = _Template()
        self.i += 1
        while self.i < len(text):
            c = text[self.i]
            if c == "\\":
                tpl.chunks[-1] += text[self.i + 1 : self.i + 2]
                self.i += 2
                continue
            if c == "`":
                self.i += 1
                break
            if c == "$" and text[self.i + 1 : self.i + 2] == "{":
                self.i += 2
                tpl.exprs.append(self.items(stop=True))
                tpl.chunks.append("")
                continue
            tpl.chunks[-1] += c
            self.i += 1
        return tpl


def _flat_text(item):
    """The text of a string or template item, with GLUE for each ${...}."""
    kind, value = item
    if kind == "str":
        return value
    return GLUE.join(value.chunks)


def _literal_tokens(items, glued_left=False, glued_right=False):
    """Class tokens from the literals in an expression.

    A comparison operand (x === 'a') is not a class. A token joined to a
    run-time value (no space between them) is only part of a class name, so
    it is not a whole class either.
    """
    tokens = []
    for n, item in enumerate(items):
        kind, value = item
        if kind == "code":
            continue
        before = items[n - 1][1] if n > 0 and items[n - 1][0] == "code" else ""
        after = items[n + 1][1] if n + 1 < len(items) and items[n + 1][0] == "code" else ""
        if re.search(r"[!=]==?\s*$", before) or re.match(r"\s*[!=]==?", after):
            continue
        if re.search(r"\bcase\s*$", before):
            continue
        # 'usage-' + status joins a value to the text; 'a' + (x ? ' b' : '')
        # cannot be told apart from it here, so only a bare name counts as glue.
        left = glued_left and n == 0 or bool(re.search(r"[\w$\]]\s*\+\s*$", before))
        right = glued_right and n == len(items) - 1 or bool(re.match(r"\s*\+\s*[\w$]", after))
        tokens += _split(_flat_text(item), left, right)
        if kind == "tpl":
            for expr in value.exprs:
                tokens += _literal_tokens(expr)
    return tokens


def _split(text, glued_left=False, glued_right=False):
    """Whitespace tokens of text, without the ones that touch a run-time value."""
    if glued_left and text[:1] and not text[:1].isspace():
        text = GLUE + text
    if glued_right and text[-1:] and not text[-1:].isspace():
        text = text + GLUE
    tokens = []
    for token in text.split():
        if GLUE not in token:
            tokens.append(token)
        elif token.strip(GLUE):
            GLUED_PARTS.append(token.replace(GLUE, "*"))
    return tokens


# The parts of class names that a run-time value completes ("provider-*"),
# collected while the class contexts are read.
GLUED_PARTS = []


def _attr_tokens(stream):
    """Class tokens from class="..." attributes in a sequence of literals.

    stream is a list of items at one nesting level. An attribute opens in one
    literal and can close in a later one ('<b class="a ' + x + ' c">').
    """
    tokens = []
    n = 0
    while n < len(stream):
        kind, value = stream[n]
        if kind == "code":
            n += 1
            continue
        if kind == "tpl":
            tokens += _template_attr_tokens(value)
            for expr in value.exprs:
                tokens += _attr_tokens(expr)
            n += 1
            continue
        text = value
        pos = 0
        while True:
            m = re.search(r"""\bclass=(["'])""", text[pos:])
            if not m:
                break
            quote = m.group(1)
            start = pos + m.end()
            end = text.find(quote, start)
            if end >= 0:
                tokens += _split(text[start:end])
                pos = end + 1
                continue
            # The attribute continues past this literal: collect the literals
            # between as expression values, up to the literal that closes it.
            tokens += _split(text[start:], glued_right=True)
            between = []
            m2 = n + 1
            while m2 < len(stream):
                k2, v2 = stream[m2]
                if k2 == "str" and quote in v2:
                    tokens += _literal_tokens(between, glued_left=False, glued_right=False)
                    tokens += _split(v2[: v2.find(quote)], glued_left=True)
                    break
                between.append(stream[m2])
                m2 += 1
            n = m2
            text = ""
            break
        n += 1
    return tokens


def _template_attr_tokens(tpl):
    """Class tokens from class="..." attributes inside one template literal."""
    tokens = []
    joined = ""
    marks = []  # (offset in joined, index of the expression)
    for k, chunk in enumerate(tpl.chunks):
        joined += chunk
        if k < len(tpl.exprs):
            marks.append((len(joined), k))
            joined += GLUE
    for m in re.finditer(r"""\bclass=(["'])""", joined):
        quote = m.group(1)
        start = m.end()
        end = start
        while end < len(joined) and joined[end] != quote:
            end += 1
        tokens += _split(joined[start:end])
        for offset, k in marks:
            if start <= offset < end:
                left = offset > start and not joined[offset - 1].isspace()
                right = offset + 1 < end and not joined[offset + 1].isspace()
                tokens += _literal_tokens(tpl.exprs[k], left, right)
    return tokens


def _call_args(items, start):
    """The items inside the parentheses that open in items[start] (code)."""
    depth = 0
    args = []
    first = True
    for kind, value in items[start:]:
        if kind != "code":
            args.append((kind, value))
            continue
        text = value
        if first:
            text = text[text.rfind("(") :]
            first = False
        piece = []
        for c in text:
            if c in "([{":
                depth += 1
                if depth == 1:
                    continue
            elif c in ")]}":
                depth -= 1
                if depth == 0:
                    if piece:
                        args.append(("code", "".join(piece)))
                    return args
            piece.append(c)
        if piece:
            args.append(("code", "".join(piece)))
    return args


def _first_arg(args):
    out = []
    for kind, value in args:
        if kind == "code" and "," in value:
            head = value.split(",", 1)[0]
            if head.strip():
                out.append(("code", head))
            return out
        out.append((kind, value))
    return out


def _statement(items, start):
    """The items of the right side of an assignment, up to its end."""
    out = []
    head = items[start][1]
    rest = head[re.search(r"className\s*\+?=", head).end() :]
    for kind, value in [("code", rest), *items[start + 1 :]]:
        if kind == "code":
            cut = re.search(r";|\n\s*\n", value)
            if cut:
                if value[: cut.start()].strip():
                    out.append(("code", value[: cut.start()]))
                return out
        out.append((kind, value))
    return out


def js_class_tokens(text):
    """Every class token in a class context of a JS source."""
    items = Lexer(text).items()
    tokens = _attr_tokens(items)
    stack = [items]
    while stack:
        level = stack.pop()
        for n, (kind, value) in enumerate(level):
            if kind == "tpl":
                stack.extend(value.exprs)
                continue
            if kind != "code":
                continue
            # The last match in this code item opens the context.
            for m in re.finditer(
                r"className\s*\+?=(?!=)|classList\.(add|remove|toggle|replace)\s*\(|"
                r"setAttribute\(\s*$",
                value,
            ):
                if m.group(0).startswith("className"):
                    if m.end() == len(value.rstrip()) or value[m.end() :].strip() == "":
                        tokens += _literal_tokens(_statement(level, n))
                elif m.group(0).startswith("setAttribute"):
                    nxt = level[n + 1] if n + 1 < len(level) else None
                    if nxt and nxt == ("str", "class"):
                        tokens += _literal_tokens(_set_attr_value(level, n + 2))
                elif value[m.end() :].strip() == "":
                    args = _call_args(level, n)
                    if m.group(1) == "toggle":
                        args = _first_arg(args)
                    tokens += _literal_tokens(args)
    return tokens


def _set_attr_value(level, start):
    """The value items of setAttribute('class', <value>): up to its closing ")"."""
    out = []
    depth = 0
    for kind, value in level[start:]:
        if kind != "code":
            out.append((kind, value))
            continue
        piece = []
        for c in value:
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    out.append(("code", "".join(piece)))
                    break
                depth -= 1
            piece.append(c)
        else:
            out.append(("code", "".join(piece)))
            continue
        break
    if out and out[0][0] == "code":
        out[0] = ("code", out[0][1].replace(",", " ", 1))
    return out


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
