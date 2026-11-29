"""No new table header or footer makes Chrome keep one more media query.

The user-agent style sheet of Chrome 158 gives thead and tfoot the value
``break-inside: if(media(overflow-block: paged): avoid;)``. Chrome keeps one
media-query set for each new thead or tfoot and does not release it. So a page
that rebuilds a table (the decision log on each new entry) grows its memory.
An author rule in css/style.css (``thead, tfoot { break-inside: avoid; }``)
wins the cascade, so Chrome does not evaluate the user-agent rule.

These tests prove two things: style.css holds the rule at its top level, and
each page that loads a script that builds a thead or a tfoot loads style.css.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web"
STYLE_CSS = WEB / "css" / "style.css"
STYLE_HREF = "/css/style.css"

# A table header or footer that a script builds: markup in a string, or the DOM API.
_BUILDS_A_HEADER = re.compile(
    r"<t(?:head|foot)\b|createElement\(\s*['\"`]t(?:head|foot)['\"`]\s*\)|\.createT(?:Head|Foot)\(",
    re.IGNORECASE,
)


def builds_a_table_header(js_text):
    """Whether a script builds a thead or a tfoot."""
    return _BUILDS_A_HEADER.search(js_text) is not None


def top_level_rules(css_text):
    """(selectors, body) for each rule of a style sheet that is not inside an at-rule."""
    text = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    rules, depth, start, prelude = [], 0, 0, ""
    for index, char in enumerate(text):
        if char == "{":
            if depth == 0:
                prelude, start = text[start:index].strip(), index + 1
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                if not prelude.startswith("@"):
                    selectors = frozenset(s.strip() for s in prelude.split(","))
                    rules.append((selectors, text[start:index]))
                start = index + 1
    return rules


def has_thead_tfoot_rule(css_text):
    """Whether a top-level rule for exactly thead and tfoot sets break-inside: avoid."""
    declaration = re.compile(r"(?:^|;)\s*break-inside\s*:\s*avoid\s*(?:;|$)")
    return any(
        selectors == {"thead", "tfoot"} and declaration.search(body)
        for selectors, body in top_level_rules(css_text)
    )


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.script_srcs, self.inline_scripts, self.stylesheets = [], [], []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            if attrs.get("src"):
                self.script_srcs.append(attrs["src"])
            else:
                self._in_script = True
        elif tag == "link" and (attrs.get("rel") or "").lower() == "stylesheet":
            self.stylesheets.append(attrs.get("href"))

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.inline_scripts.append(data)


def read_page(page):
    parser = _Page()
    parser.feed(page.read_text(encoding="utf-8"))
    return parser


def header_builders(page):
    """The scripts of a page (its own script files, and "inline") that build a table header.

    Each local script ("/..." but not "//host/...") must exist, so that no script is skipped.
    """
    parts = read_page(page)
    found = []
    for src in parts.script_srcs:
        if not src.startswith("/") or src.startswith("//"):
            continue
        path = WEB / src.split("?", 1)[0].lstrip("/")
        assert path.is_file(), f"{page.name} loads {src}, which is not a file in jacked/data/web"
        if builds_a_table_header(path.read_text(encoding="utf-8")):
            found.append(src)
    if any(builds_a_table_header(text) for text in parts.inline_scripts):
        found.append("inline")
    return found


PAGES = sorted(WEB.rglob("*.html"))


def test_style_css_gives_thead_and_tfoot_their_own_break_inside():
    assert has_thead_tfoot_rule(STYLE_CSS.read_text(encoding="utf-8")), (
        "css/style.css needs the top-level rule thead, tfoot { break-inside: avoid; }"
    )


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.relative_to(WEB).as_posix())
def test_each_page_that_builds_a_table_header_loads_style_css(page):
    builders = header_builders(page)
    if builders:
        assert STYLE_HREF in read_page(page).stylesheets, (
            f"{page.name} builds a thead or a tfoot ({', '.join(builders)}) and does not load {STYLE_HREF}"
        )


def test_the_reader_finds_the_scripts_that_build_a_table_header():
    """A wrong pattern or a wrong folder would find no builder, and each page would pass."""
    scripts = {p.relative_to(WEB).as_posix() for p in (WEB / "js").rglob("*.js") if "vendor" not in p.parts}
    builders = {s for s in scripts if builds_a_table_header((WEB / s).read_text(encoding="utf-8"))}
    assert {"js/components/auto-swap.js", "js/components/analytics.js"} <= builders
    assert "/js/components/auto-swap.js" in header_builders(WEB / "index.html")
    assert STYLE_HREF in read_page(WEB / "index.html").stylesheets


@pytest.mark.parametrize("source", [
    "html += '<thead><tr><th>When</th></tr></thead>';",
    'el.innerHTML = `<THEAD class="x">`;',
    "row = '<tfoot>';",
    "document.createElement('thead');",
    'document.createElement( "tfoot" )',
    "table.createTHead();",
    "table.createTFoot();",
])
def test_the_header_pattern_sees_each_way_to_build_one(source):
    assert builds_a_table_header(source)


@pytest.mark.parametrize("source", [
    "html += '<th>When</th>';",
    "const thread = getThread();",
    "html += '<theadline>';",
    "document.createElement('th');",
    "// a table header (thead) is not built here",
])
def test_the_header_pattern_passes_other_text(source):
    assert not builds_a_table_header(source)


@pytest.mark.parametrize(("css", "found"), [
    ("thead, tfoot { break-inside: avoid; }", True),
    ("tfoot,thead{break-inside:avoid}", True),
    ("p { color: red; }\nthead, tfoot {\n    break-inside: avoid;\n}\n", True),
    ("@media print { thead, tfoot { break-inside: avoid; } }", False),
    ("/* thead, tfoot { break-inside: avoid; } */", False),
    ("thead { break-inside: avoid; }", False),
    ("thead, tfoot { break-inside: auto; }", False),
    ("thead, tfoot { page-break-inside: avoid; }", False),
])
def test_the_rule_reader_sees_only_a_top_level_rule_for_both(css, found):
    assert has_thead_tfoot_rule(css) is found
