"""One pass over a file of a language with braces: where each bracket closes, the comments, the strings and the damage.

``BraceIndex`` reads TypeScript, JavaScript, Go and Rust. The scanners of the
loss report (``jacked.testdiet.loss_braces``) read each test of a file with
it. This module was a part of ``loss_braces`` (a pure move, when that module
got near 500 lines).
"""

from __future__ import annotations

import bisect
import re


def skip_quoted(text: str, i: int, quote: str, multiline: bool) -> int:
    """Return the index after the string that starts at ``text[i]``, or -1 when it does not close."""
    j = i + 1
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == quote:
            return j + 1
        if text[j] == "\n" and not multiline:
            return -1
        j += 1
    return -1


_CHAR = re.compile(r"'(?:\\.[^'\n]{0,9}|[^'\\\n])'")
PAIRS = {"(": ")", "[": "]", "{": "}"}
# A "/" after one of these characters (or after one of these words) is in
# expression position, so it starts a regex literal. "<" and "}" are left out,
# so a JSX close tag ("</div>", "{y} />") is never read as a regex.
_REGEX_AFTER = set("(,=:[!&|?;{+-*%~^>")
_REGEX_WORDS = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void",
                "throw", "instanceof", "yield", "await"}


def _regex_start(text: str, j: int) -> bool:
    """Return True when the "/" at ``text[j]`` is in expression position (it starts a regex literal)."""
    k = j - 1
    while k >= 0 and text[k] in " \t\r\n":
        k -= 1
    if k < 0 or text[k] in _REGEX_AFTER:
        return True
    end = k + 1
    while k >= 0 and (text[k].isalnum() or text[k] in "_$"):
        k -= 1
    return text[k + 1:end] in _REGEX_WORDS


def _skip_regex(text: str, j: int, dead: set[tuple[int, bool]]) -> int:
    """Return the index after the regex literal at ``text[j]``, or -1 when it does not close on its line.

    A "/" inside a class (``[...]``) or after a backslash does not end it.
    A literal that does not close on its line is a division, not a regex.
    ``dead`` holds each scan state (position, in a class) that an earlier
    scan of the file found to end with no close. The scan from a state
    depends only on that state, so a scan that reaches one stops. Each
    state is added one time, so all the scans of a file read each
    character a bounded number of times.
    """
    i, in_class = j + 1, False
    seen: list[tuple[int, bool]] = []
    while i < len(text):
        if (i, in_class) in dead:
            break
        seen.append((i, in_class))
        ch = text[i]
        if ch == "\n":
            break
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            i += 1
            while i < len(text) and text[i].isalpha():
                i += 1
            return i
        i += 1
    dead.update(seen)
    return -1


class BraceIndex:
    """One pass over a file: where each bracket closes, the comments and strings, and the damage.

    Damage is a string that does not close (it ends at the line end) or a
    bracket that has no partner. A body that holds damage is not read.
    ``script`` is True for JavaScript and TypeScript: a ``/`` can start a
    regex literal, and a one-line quote that does not close on its line is
    text, not a string. JS and TS strings cannot span lines, and JSX text
    holds apostrophes (``<p>Don't panic</p>``). Only a block comment or a
    template string that does not close is damage there.
    """

    def __init__(self, text: str, quotes: str, multiline: str, chars: bool, script: bool = False) -> None:
        self.closes: dict[int, int] = {}
        self.spans: dict[int, int] = {}
        #: The start of each comment or string that does not close.
        self.unclosed: list[int] = []
        self._damage: list[int] = []
        self._stack: list[tuple[str, int]] = []
        self._script = script
        # Linear scans: for a one-line script quote, the line end before which no quote of that
        # kind closes (a later start on that line ends the same way); for a regex, the dead states.
        self._no_close: dict[str, int] = {}
        dead: set[tuple[int, bool]] = set()
        j, size = 0, len(text)
        while j < size:
            ch = text[j]
            char = _CHAR.match(text, j) if chars and ch == "'" else None
            end: int | None
            if char:
                end = char.end()
            elif ch in quotes:
                end = self._quote_end(text, j, ch in multiline)
            elif text.startswith("//", j):
                newline = text.find("\n", j)
                end = size if newline < 0 else newline
            elif text.startswith("/*", j):
                close = text.find("*/", j + 2)
                if close < 0:
                    self._damage.append(j)
                    self.unclosed.append(j)
                end = size if close < 0 else close + 2
            elif script and ch == "/" and _regex_start(text, j) and (end := _skip_regex(text, j, dead)) > 0:
                pass
            else:
                self._bracket(ch, j)
                end = None
            if end is None:
                j += 1
                continue
            self.spans[j] = end
            j = end
        self._starts = sorted(self.spans)
        self._damage = sorted(self._damage)

    def _quote_end(self, text: str, j: int, multiline: bool) -> int | None:
        """The end of the string at ``text[j]``, or None when a script quote is text (go on at ``j + 1``).

        A string that does not close is damage, and it ends at the line end.
        """
        ch = text[j]
        one_line_script = self._script and not multiline
        # An earlier quote of this kind failed, and every later one fails the same way (it reads the
        # same escapes): before the line end for a one-line quote, before the file end for a multi-line one.
        known = j < self._no_close.get(ch, -1)
        if known and one_line_script:
            return None  # text
        end = -1 if known else skip_quoted(text, j, ch, multiline)
        if end >= 0:
            return end
        newline = text.find("\n", j)
        line_end = len(text) if newline < 0 else newline
        if one_line_script:
            self._no_close[ch] = line_end
            return None  # JSX text, not a string
        if multiline:
            self._no_close[ch] = len(text)
        self._damage.append(j)
        self.unclosed.append(j)
        return line_end

    def _bracket(self, ch: str, j: int) -> None:
        """Pair a bracket at ``text[j]``. A close with no open, or an open that a close skips, is damage."""
        if ch in PAIRS:
            self._stack.append((PAIRS[ch], j))
        elif ch in ")]}":
            if any(want == ch for want, _ in self._stack):
                while self._stack[-1][0] != ch:
                    self._damage.append(self._stack.pop()[1])
                self.closes[self._stack.pop()[1]] = j + 1
            else:
                self._damage.append(j)

    def damage_reason(self, text: str) -> str | None:
        """The file-level reason when a comment or a string does not close, else None."""
        if not self.unclosed:
            return None
        return f"a comment or a string does not close at line {text.count(chr(10), 0, self.unclosed[0]) + 1}"

    def in_code(self, pos: int) -> bool:
        """Return True when ``pos`` is not in a comment or a string."""
        k = bisect.bisect_right(self._starts, pos) - 1
        return k < 0 or pos >= self.spans[self._starts[k]]

    def body(self, start: int) -> int:
        """Return the index after the bracket that closes the one at ``start``, or -1 when it is not read."""
        end = self.closes.get(start, -1)
        k = bisect.bisect_left(self._damage, start)
        if end < 0 or (k < len(self._damage) and self._damage[k] < end):
            return -1
        return end
