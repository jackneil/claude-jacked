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
# max-w-sm). A literal that ends in one of these words and a "-", joined to a
# run-time value, builds a utility from parts: the CLI sees only whole words
# in the source, so that utility gets no CSS.
UTILITY_ROOTS = frozenset("""
    accent align animate aspect backdrop basis bg blur border bottom break brightness caret col
    columns content contrast cursor decoration delay divide drop duration ease end fill flex font
    from gap grayscale grid grow h hue indent inset invert items justify leading left line list m
    max mb me min ml mr ms mt mx my object opacity order origin outline overflow overscroll p pb pe
    pl place placeholder pr ps pt px py right ring rotate rounded row saturate scale scroll self
    sepia shadow shrink size skew space start stroke text to top touch tracking transition
    translate underline via w whitespace will z
""".split())

_PIECE = re.compile(r"""[^\s"'`<>=;,(){}]+""")


def _pieces_of(text):
    """The words of a literal, split where markup or a list could split a class."""
    return _PIECE.findall(text)


def glued_parts(text):
    """Every word in every literal of text that a run-time value joins.

    A template expression joins the words on each side of it with no space
    between them: `text-${c}-400` gives "text-*-400". A string literal joins
    the value of a "+" on its side: "bg-" + c gives "bg-*".
    """
    found = []
    stack = [Lexer(text).items()]
    while stack:
        level = stack.pop()
        for n, (kind, value) in enumerate(level):
            if kind == "tpl":
                stack.extend(value.exprs)
                joined = GLUE.join(value.chunks)
                found += [w.replace(GLUE, "*") for w in _pieces_of(joined) if GLUE in w and w.strip(GLUE)]
                continue
            if kind != "str" or not value:
                continue
            before = level[n - 1][1] if n and level[n - 1][0] == "code" else ""
            after = level[n + 1][1] if n + 1 < len(level) and level[n + 1][0] == "code" else ""
            words = _pieces_of(value)
            if not words:
                continue
            if re.search(r"\+\s*$", before) and not value[:1].isspace():
                found.append("*" + words[0])
            if re.match(r"\s*\+", after) and not value[-1:].isspace():
                found.append(words[-1] + "*")
    return found


def is_utility_part(part):
    """True when part (with "*" for the value) is a piece of a Tailwind utility."""
    bare = re.sub(r"^(?:[\w-]+:)+", "", part.lstrip("!"))  # hover:, md:, dark: ...
    if re.match(r"^\*-?\[|^\*-\d|^\*/\d", bare):
        return True  # ${color}-500, ${c}/30, ${x}-[3px]: the tail of a utility
    head = bare.split("*", 1)[0]
    if not head.endswith("-"):
        return False
    return head[:-1].split("-", 1)[0] in UTILITY_ROOTS
