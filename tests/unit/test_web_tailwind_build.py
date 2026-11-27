"""The dashboard ships prebuilt Tailwind CSS, not the in-browser compiler.

The Play runtime compiled CSS inside each tab and added about 40 MB to it.
scripts/build_css.sh now builds jacked/data/web/css/tailwind.css once, with
the standalone CLI that its hash pins. These tests prove four things:

- No page loads the runtime, and the built file is the last style in <head>,
  so Tailwind still wins ties against the house stylesheets.
- Every class that a page or a script writes into a class context has a rule
  in the built CSS or in a house stylesheet, or is a hook that a script finds.
- The committed CSS matches its inputs (the config, the build script, the
  pages and the scripts).
- The build script refuses a CLI whose SHA-256 it does not list.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests._platform import shebang_exec_supported

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "jacked" / "data" / "web"
VENDOR = WEB / "js" / "vendor"
CSS = WEB / "css" / "tailwind.css"
CONFIG = WEB / "tailwind.config.js"
SCRIPT = ROOT / "scripts" / "build_css.sh"
HOUSE_CSS = ("style.css", "token-pills.css", "swal-dark.css")

# Every asset that scripts/build_css.sh can choose, from the sha256sums.txt
# of the official v3.4.17 release.
RELEASE_ASSETS = {
    "tailwindcss-macos-arm64": "a1d0c7985759accca0bf12e51ac1dcbf0f6cf2fffb62e6e0f62d091c477a10a3",
    "tailwindcss-macos-x64": "6cbdad74be776c087ffa5e9a057512c54898f9fe8828d3362212dfe32fc933a3",
    "tailwindcss-linux-arm64": "69b1378b8133192d7d2feb12a116fa12d035594f58db3eff215879e4ad8cf39b",
    "tailwindcss-linux-x64": "7d24f7fa191d2193b78cd5f5a42a6093e14409521908529f42d80b11fde1f1d4",
    "tailwindcss-windows-x64.exe": "67f1c5e3f5a03406a7bf5badf5ada09b79f3ae78ec43450c15f7e983068da346",
}


def _pages():
    return sorted(WEB.glob("*.html"))


def _scripts():
    return sorted(p for p in (WEB / "js").rglob("*.js") if VENDOR not in p.parents)


def _read(path):
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The built CSS and the house CSS: which classes have a rule
# ---------------------------------------------------------------------------

_CLASS_SELECTOR = re.compile(r"\.((?:\\.|[A-Za-z0-9_-])+)")


def _selector_classes(css_text):
    """Every class name that a selector in css_text names, unescaped."""
    css_text = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    # Only selector text: the part before each "{".
    names = set()
    for selector in re.findall(r"([^{}]+)\{", css_text):
        if selector.lstrip().startswith("@"):
            continue
        for raw in _CLASS_SELECTOR.findall(selector):
            names.add(re.sub(r"\\(.)", r"\1", raw))
    return names


def _built_classes():
    return _selector_classes(_read(CSS))


class _Styles(HTMLParser):
    def __init__(self):
        super().__init__()
        self.css = []
        self.scripts = []
        self._target = None

    def handle_starttag(self, tag, attrs):
        if tag == "style":
            self._target = self.css
        elif tag == "script" and not dict(attrs).get("src"):
            self._target = self.scripts

    def handle_endtag(self, tag):
        if tag in {"style", "script"}:
            self._target = None

    def handle_data(self, data):
        if self._target is not None:
            self._target.append(data)


def _page_parts(page):
    parser = _Styles()
    parser.feed(_read(page))
    return parser


def _house_classes():
    names = set()
    for name in HOUSE_CSS:
        names |= _selector_classes(_read(WEB / "css" / name))
    for page in _pages():
        names |= _selector_classes("\n".join(_page_parts(page).css))
    return names


# ---------------------------------------------------------------------------
# A small JS lexer: string literals and template literals, with their nesting
# ---------------------------------------------------------------------------

GLUE = "\x01"  # Marks a place where a run-time value joins the text.


class _Template:
    """A template literal: static chunks, with an expression between each pair."""

    def __init__(self):
        self.chunks = [""]
        self.exprs = []


class _Lexer:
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
            _FRAGMENTS.append(token.replace(GLUE, "*"))
    return tokens


# The parts of class names that a run-time value completes ("provider-*"),
# collected while the class contexts are read.
_FRAGMENTS = []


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


def _js_class_tokens(text):
    """Every class token in a class context of a JS source."""
    items = _Lexer(text).items()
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


def _html_class_tokens(page):
    """Class tokens of a page: its static class attributes and its inline scripts."""
    text = _read(page)
    static = re.sub(r"<script\b[^>]*>.*?</script>", "", text, flags=re.S | re.I)
    tokens = []
    for value in re.findall(r"""\bclass=(?:"([^"]*)"|'([^']*)')""", static):
        tokens += (value[0] or value[1]).split()
    for script in _page_parts(page).scripts:
        tokens += _js_class_tokens(script)
    return tokens


def _hook_classes():
    """Classes that scripts find by selector or test, which need no CSS rule."""
    hooks = set()
    for path in [*_scripts(), *_pages()]:
        items = _Lexer(_read(path)).items() if path.suffix == ".js" else []
        if path.suffix == ".html":
            for script in _page_parts(path).scripts:
                items += _Lexer(script).items()
        stack = [items]
        while stack:
            level = stack.pop()
            for n, (kind, value) in enumerate(level):
                if kind == "tpl":
                    stack.extend(value.exprs)
                    hooks.update(re.findall(r"(?<![\w$])\.([A-Za-z_][\w-]*)", "".join(value.chunks)))
                elif kind == "str":
                    hooks.update(re.findall(r"(?<![\w$])\.([A-Za-z_][\w-]*)", value))
                    before = level[n - 1][1] if n and level[n - 1][0] == "code" else ""
                    if re.search(r"(?:classList\.contains|getElementsByClassName)\(\s*$", before):
                        hooks.update(value.split())
    return hooks


def _class_contexts():
    """(file, token) for every class token in every page and script."""
    found = []
    for page in _pages():
        found += [(page.name, t) for t in _html_class_tokens(page)]
    for script in _scripts():
        rel = script.relative_to(WEB).as_posix()
        found += [(rel, t) for t in _js_class_tokens(_read(script))]
    return found


# ---------------------------------------------------------------------------
# The input digest that the CSS header records
# ---------------------------------------------------------------------------


def input_digest():
    """The digest of every build input. scripts/build_css.sh computes the same."""
    paths = [SCRIPT, CONFIG, *_pages(), *_scripts()]
    digest = hashlib.sha256()
    for path in sorted(set(paths), key=lambda p: p.relative_to(ROOT).as_posix()):
        data = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\n")
        digest.update(hashlib.sha256(data).hexdigest().encode() + b"\n")
    return digest.hexdigest()


def _safelist():
    """(token, comment) for each entry of the safelist in the config."""
    text = _read(CONFIG)
    body = re.search(r"safelist:\s*\[(.*?)\n\s*\]", text, flags=re.S).group(1)
    return re.findall(r"'([^']+)',[ \t]*(?://[ \t]*(.*))?", body)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_no_page_loads_the_tailwind_runtime():
    assert not list(VENDOR.glob("tailwindcss*")), "the Play runtime is still vendored"
    for page in _pages():
        srcs = re.findall(r"""<script\b[^>]*\bsrc=["']([^"']+)""", _read(page), flags=re.I)
        assert not [s for s in srcs if "tailwind" in s.lower()], f"{page.name} loads the Tailwind runtime"
        inline = "\n".join(_page_parts(page).scripts)
        assert "tailwind" not in inline.lower(), f"{page.name} configures the Tailwind runtime"
    for script in _scripts():
        assert not re.search(r"\btailwind\.config\s*=|cdn\.tailwindcss", _read(script)), script.name


class _Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.children = []
        self._depth = 0
        self._in_head = False

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self._in_head = True
            return
        if self._in_head:
            if self._depth == 0:
                self.children.append((tag, dict(attrs)))
            if tag not in {"meta", "link", "base"}:
                self._depth += 1

    def handle_startendtag(self, tag, attrs):
        if self._in_head and self._depth == 0:
            self.children.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        if tag == "head":
            self._in_head = False
        elif self._in_head and tag not in {"meta", "link", "base"}:
            self._depth -= 1


def test_the_tailwind_link_is_the_last_element_of_head():
    """The Play runtime appended its style after every house stylesheet, so
    Tailwind won ties. The built file keeps that place."""
    head = _Head()
    head.feed(_read(WEB / "index.html"))
    tag, attrs = head.children[-1]
    assert (tag, attrs.get("rel"), attrs.get("href")) == ("link", "stylesheet", "/css/tailwind.css")
    stylesheets = [a.get("href") for t, a in head.children if t == "link" and a.get("rel") == "stylesheet"]
    assert stylesheets == [
        "/css/style.css",
        "/css/token-pills.css",
        "/css/swal-dark.css",
        "/css/tailwind.css",
    ]


def test_the_css_header_matches_the_inputs():
    """A stale tailwind.css misses the classes that a new page or script uses.
    Run scripts/build_css.sh and commit the CSS when this test fails."""
    header = _read(CSS).split("\n", 1)[0]
    m = re.search(r"tailwindcss v(\S+)\. Do not edit\. inputs-sha256: ([0-9a-f]{64})", header)
    assert m, header
    assert m.group(1) == "3.4.17"
    assert m.group(2) == input_digest(), "tailwind.css is stale: run scripts/build_css.sh"


def _copy_of_the_tree(tmp_path):
    """A copy of the build inputs, so a test run never writes the real CSS."""
    tree = tmp_path / "repo"
    shutil.copytree(WEB, tree / "jacked" / "data" / "web")
    (tree / "scripts").mkdir()
    shutil.copy2(SCRIPT, tree / "scripts" / "build_css.sh")
    return tree


@pytest.mark.skipif(sys.platform == "win32", reason="the build script needs bash")
def test_a_rebuild_with_the_pinned_cli_gives_the_committed_css(tmp_path):
    """Runs only when TAILWIND_CLI names a downloaded CLI; the suite downloads nothing."""
    cli = os.environ.get("TAILWIND_CLI")
    if not cli or not Path(cli).is_file():
        pytest.skip("set TAILWIND_CLI to the downloaded v3.4.17 CLI to rebuild")
    tree = _copy_of_the_tree(tmp_path)
    proc = subprocess.run(
        ["bash", str(tree / "scripts" / "build_css.sh")],
        capture_output=True, text=True, env={**os.environ, "TAILWIND_CLI": cli}, timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    rebuilt = (tree / "jacked" / "data" / "web" / "css" / "tailwind.css").read_bytes()
    assert rebuilt.replace(b"\r\n", b"\n") == CSS.read_bytes().replace(b"\r\n", b"\n")


# Classes with no rule on purpose, each with the reason.
MARKERS = {
    "dark": "index.html: the darkMode: 'class' switch; no dark: variant is in use",
    "account-menu-item": "read by tests/unit/test_web_js_accounts_rerender_gate.py",
    "reset-caption": "read by tests/unit/test_web_js_panel.py",
    "reset-text": "read by tests/unit/test_web_js_plan_windows.py",
    "pack-status": "js/components/settings.js:903, a marker with no rule and no reader",
    "hover:bg-slate-750": (
        "js/components/auto-swap.js:163: the theme has no slate-750, so the Play runtime "
        "made no rule for it either; it stays as it was so the page does not change"
    ),
}


def test_every_class_in_a_class_context_is_in_the_css_or_is_a_house_class():
    known = _built_classes() | _house_classes() | _hook_classes() | set(MARKERS)
    missing = sorted({f"{where}: {token}" for where, token in _class_contexts() if token not in known})
    assert not missing, "classes with no rule (rebuild the CSS or add a house rule):\n" + "\n".join(missing)


def test_the_class_reader_sees_each_context_shape():
    """The class test is only as good as its reader: prove each shape."""
    js = """
        // don't: a quote in a comment does not open a string
        const re = /'"/g;
        a.innerHTML = `<b class="tw-static ${on ? 'tw-picked' : 'tw-other'}">x</b>`;
        b.innerHTML = '<i class="tw-left ' + extra + ' tw-right">';
        c.className = 'tw-assigned' + (x ? ' tw-maybe' : '');
        d.classList.add('tw-added', 'tw-second');
        d.classList.toggle('tw-toggled', mode === 'not-a-class');
        e.setAttribute('class', 'tw-attr ' + cls);
        f.className = 'usage-' + status;
        g.innerHTML = `<p class="provider-${p} tw-after">`;
    """
    _FRAGMENTS.clear()
    tokens = set(_js_class_tokens(js))
    assert set(_FRAGMENTS) == {"usage-*", "provider-*"}
    assert tokens == {
        "tw-static", "tw-picked", "tw-other", "tw-left", "tw-right", "tw-assigned",
        "tw-maybe", "tw-added", "tw-second", "tw-toggled", "tw-attr", "tw-after",
    }


# Every class name that a run-time value completes or joins, with what joins
# it. No Tailwind utility is built from parts: a value never completes one,
# because the CLI finds only whole words in the source. A new entry here needs
# its classes in the safelist or a house rule for each value.
FRAGMENTS = {
    "provider-*": "provider-claude, -codex, -grok: house rules (panel.html); util/provider.js:66 and :77",
    "provider-**": "accounts.js:554 and panel.js:152: provider-<name>, then ' opacity-60' or ' is-active'",
    "claude*": "panel.js:168: the 'claude' default of provider-${...}, then ' is-active'",
    "has-rail*": "panel.js:179: has-rail, then ' has-active' (house rules in panel.html)",
    "flex-1**": "usage.js:151 and :167: flex-1, then ' opacity-60' and ' opacity-40' (safelisted)",
    "break-all*": "logs-server.js:186: break-all, then ' hidden' (safelisted)",
    "status-*": "websocket.js:528: status-checking, -done, -failed, -queued (style.css)",
    "usage-*": "websocket.js:772: usage-checking, -done, -failed (style.css)",
}


def test_no_tailwind_class_is_built_from_parts():
    """bg-${color}-500 would get no CSS: the CLI sees only whole words."""
    _FRAGMENTS.clear()
    _class_contexts()
    assert set(_FRAGMENTS) == set(FRAGMENTS)


def test_every_safelisted_class_is_in_the_css():
    entries = _safelist()
    assert entries, "the safelist is empty"
    built = _built_classes()
    missing = [token for token, _ in entries if token not in built]
    assert not missing, missing
    uncited = [token for token, comment in entries if not re.search(r"\S+\.(?:js|html):\d+", comment or "")]
    assert not uncited, f"each safelist entry cites its source file:line: {uncited}"


def test_the_build_script_pins_the_cli_hash():
    text = _read(SCRIPT)
    assert 'VERSION="3.4.17"' in text
    for asset, digest in RELEASE_ASSETS.items():
        line = next((ln for ln in text.splitlines() if f'ASSET="{asset}"' in ln), "")
        var = re.search(r'SHA="\$(\w+)"', line)
        assert var, f"no case for {asset}"
        assert f'{var.group(1)}="{digest}"' in text, asset
    assert "npx" not in re.sub(r"#.*", "", text), "the build must not use npx"
    assert 'if [ "$ACTUAL" != "$SHA" ]; then' in text


@pytest.mark.skipif(not shebang_exec_supported(), reason="the fake CLI is a shell script")
@pytest.mark.skipif(shutil.which("bash") is None, reason="no bash")
def test_the_build_script_refuses_a_cli_it_does_not_pin(tmp_path):
    tree = _copy_of_the_tree(tmp_path)
    out = tree / "jacked" / "data" / "web" / "css" / "tailwind.css"
    before = out.read_bytes()
    fake = tmp_path / "tailwindcss"
    marker = tmp_path / "ran"
    fake.write_bytes(f"#!/bin/sh\ntouch '{marker}'\n".encode())
    fake.chmod(0o755)
    proc = subprocess.run(
        ["bash", str(tree / "scripts" / "build_css.sh")],
        capture_output=True, text=True, env={**os.environ, "TAILWIND_CLI": str(fake)}, timeout=60,
    )
    assert proc.returncode != 0
    assert "refused" in proc.stderr
    assert not marker.exists(), "the script ran a CLI it does not pin"
    assert out.read_bytes() == before


def test_no_house_keyframes_share_a_name_with_tailwind():
    """tailwind.css loads last, so its @keyframes win a name clash on every
    page. The Play runtime emitted a keyframes rule only on a page that used
    it, so a clash (house "pulse" against animate-pulse) changed motion only
    there. A house animation needs its own name."""
    def keyframes(text):
        return set(re.findall(r"@keyframes\s+([\w-]+)", re.sub(r"/\*.*?\*/", "", text, flags=re.S)))

    tailwind = keyframes(_read(CSS))
    house = set()
    for name in HOUSE_CSS:
        house |= keyframes(_read(WEB / "css" / name))
    assert tailwind, "the built CSS has no keyframes: the test reads the wrong file"
    assert not tailwind & house


def test_the_css_keeps_the_safari_text_decoration_prefixes():
    """Safari has no unprefixed text-decoration-style (caniuse, text-decoration,
    note 2). Without the -webkit- longhand a dotted underline draws solid."""
    rules = dict(re.findall(r"\n(\.[\w-]+) \{([^}]*)\}", _read(CSS)))
    assert "-webkit-text-decoration-style: dotted" in rules[".decoration-dotted"]
    assert "-webkit-text-decoration-line: underline" in rules[".underline"]
    assert 'export BROWSERSLIST="defaults, safari >= 12"' in _read(SCRIPT)
