"""Each class that the dashboard writes has a rule in the built Tailwind CSS.

Every class that a page or a script writes into a class context has a rule
in the built CSS (jacked/data/web/css/tailwind.css) or in a house stylesheet,
or is a hook that a script finds. No Tailwind utility is built from parts at
run time, because the CLI finds only whole words in the source. Each
safelist entry of the config has a rule and cites a file that holds the
class. The build tests are in test_web_tailwind_build.py.
"""

import functools
import re

import pytest

from tests._js_class_lexer import GLUED_PARTS, Lexer, js_class_tokens
from tests._tailwind_utility_parts import UTILITY_ROOTS, VARIANTS, bare_utility, utility_parts
from tests.unit.test_web_tailwind_build import CONFIG, CSS, HOUSE_CSS, WEB, _page_parts, _pages, _read, _scripts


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



def _house_classes():
    names = set()
    for name in HOUSE_CSS:
        names |= _selector_classes(_read(WEB / "css" / name))
    for page in _pages():
        names |= _selector_classes("\n".join(_page_parts(page).css))
    return names


def _html_class_tokens(page):
    """Class tokens of a page: its static class attributes and its inline scripts."""
    text = _read(page)
    static = re.sub(r"<script\b[^>]*>.*?</script\b[^>]*>", "", text, flags=re.S | re.I)
    tokens = []
    for value in re.findall(r"""\bclass=(?:"([^"]*)"|'([^']*)')""", static):
        tokens += (value[0] or value[1]).split()
    for script in _page_parts(page).scripts:
        tokens += js_class_tokens(script)
    return tokens


def _hook_classes():
    """Classes that scripts find by selector or test, which need no CSS rule."""
    hooks = set()
    for path in [*_scripts(), *_pages()]:
        items = Lexer(_read(path)).items() if path.suffix == ".js" else []
        if path.suffix == ".html":
            for script in _page_parts(path).scripts:
                items += Lexer(script).items()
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
        found += [(rel, t) for t in js_class_tokens(_read(script))]
    return found



def _safelist():
    """(token, comment) for each entry of the safelist in the config."""
    text = _read(CONFIG)
    body = re.search(r"safelist:\s*\[(.*?)\n\s*\]", text, flags=re.S).group(1)
    return re.findall(r"'([^']+)',[ \t]*(?://[ \t]*(.*))?", body)



# Classes with no rule on purpose: (the reason, the "<file> <symbol>" that
# writes the class, the test file that reads it or None).
# test_every_fragment_and_marker_citation_is_current checks each citation.
MARKERS = {
    "dark": ("the darkMode: 'class' switch; no dark: variant is in use", "index.html <html>", None),
    "account-menu-item": ("a hook of the gate tests", "js/components/account-menu.js renderAccountMenuItem()",
                          "tests/unit/test_web_js_accounts_rerender_gate.py"),
    "reset-caption": ("a hook of the panel tests", "js/components/usage.js renderUsageBar()",
                      "tests/unit/test_web_js_panel.py"),
    "reset-text": ("a hook of the plan-window tests", "js/components/usage.js renderUsageBar()",
                   "tests/unit/test_web_js_plan_windows.py"),
    "pack-status": ("a marker with no rule and no reader", "js/components/settings.js _renderPacksSection()", None),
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
    GLUED_PARTS.clear()
    tokens = set(js_class_tokens(js))
    assert set(GLUED_PARTS) == {"usage-*", "provider-*"}
    assert tokens == {
        "tw-static", "tw-picked", "tw-other", "tw-left", "tw-right", "tw-assigned",
        "tw-maybe", "tw-added", "tw-second", "tw-toggled", "tw-attr", "tw-after",
    }


# Every class name that a run-time value completes or joins, with what joins
# it. No Tailwind utility is built from parts: a value never completes one,
# because the CLI finds only whole words in the source. A new entry here needs
# its classes in the safelist or a house rule for each value.
FRAGMENTS = {
    "provider-*": ("provider-claude, -codex, -grok: house rules (panel.html)",
                   ("js/util/provider.js providerGlyph()", "js/util/provider.js providerBadge()")),
    "provider-**": ("provider-<name>, then ' opacity-60' or ' is-active'",
                    ("js/components/accounts.js renderAccountCard()", "js/components/panel.js buildSingleAccountHtml()")),
    "claude*": ("the 'claude' default of provider-${...}, then ' is-active'",
                ("js/components/panel.js buildMultiOrgLoginHtml()",)),
    "has-rail*": ("has-rail, then ' has-active' (house rules in panel.html)",
                  ("js/components/panel.js buildMultiOrgLoginHtml()",)),
    "flex-1**": ("flex-1, then ' opacity-60' and ' opacity-40' (safelisted)",
                 ("js/components/usage.js renderUsageBar()",)),
    "break-all*": ("break-all, then ' hidden' (safelisted)", ("js/components/logs-server.js _srvCreateLine()",)),
    "status-*": ("status-checking, -done, -failed, -queued (style.css)",
                 ("js/usage-card-patch.js _usageInjectOverlay()",)),
    "usage-*": ("usage-checking, -done, -failed (style.css)", ("js/websocket.js on('usage_refresh_progress')",)),
}


# House class prefixes that a run-time value completes. Each has house rules
# for its values. A house prefix whose first word were a utility root (none
# is today) would be listed here.
HOUSE_PREFIXES = ("provider-", "usage-", "status-", "section-", "key-", "env-", "data-")


def _utility_roots():
    """The hand list of utility roots, plus the first word of every utility in
    the built CSS that has more words (bg in bg-red-500, inline in
    inline-flex): a root in use today is never missing. A one-word utility
    (group, block, hidden) takes no suffix, so it adds no root."""
    derived = set()
    for name in _built_classes():
        bare = bare_utility(re.sub(r"^.*:", "", name))
        root, _, rest = bare.partition("-")
        if rest and not bare.startswith("-"):
            derived.add(root)
    return UTILITY_ROOTS | derived


def _variants():
    """The hand list of variants, plus every variant in the built CSS."""
    found = set()
    for name in _built_classes():
        found.update(part for part in name.split(":")[:-1] if "[" not in part)
    return VARIANTS | found


@functools.lru_cache(maxsize=4)
def _scan_vocabulary(css_text):
    """(roots, variants, classes) for one text of the built CSS."""
    return _utility_roots(), _variants(), frozenset(_built_classes())


def _built_from_parts(text, roots=None):
    # The house check reads the utility itself, after its variants: a variant
    # such as data-[open]: must not hide a utility that it carries.
    known_roots, variants, classes = _scan_vocabulary(_read(CSS))
    words = utility_parts(text, known_roots if roots is None else roots, variants, classes=classes)
    return [w for w in words if not bare_utility(w).startswith(HOUSE_PREFIXES)]


def _all_sources():
    """(name, JS text) for every script and every inline script of a page."""
    out = [(s.relative_to(WEB).as_posix(), _read(s)) for s in _scripts()]
    for page in _pages():
        out += [(page.name, script) for script in _page_parts(page).scripts]
    return out


def test_no_tailwind_class_is_built_from_parts():
    """bg-${color}-500 would get no CSS: the CLI sees only whole words.

    Two checks. Inside class contexts, the parts that a value completes must
    be the known house parts. In every string and template literal of every
    script (a class string is often built in a variable first), no word may
    end in a utility root and "-" or "-[", and no word after a joint may
    start with a utility tail, whatever joins the value.
    """
    GLUED_PARTS.clear()
    _class_contexts()
    assert set(GLUED_PARTS) == set(FRAGMENTS)
    roots = _utility_roots()
    built = sorted(f"{name}: {word}" for name, text in _all_sources() for word in _built_from_parts(text, roots))
    assert not built, (
        "a Tailwind utility is built from parts (write each class whole):\n" + "\n".join(built)
        + "\nIf a word is an element id or a house class, not a utility, add its prefix to"
        " HOUSE_PREFIXES in this file. Do not rename a working id."
    )


@pytest.mark.parametrize("source", [
    "const v = `text-${c}-400`; el.className = v;",
    'const v = "bg-" + c + "-900"; el.className = v;',
    'const M = {ok: "bg-" + c}; el.classList.add(M.ok);',
    "const v = `${tone}-500`;",
    "const v = `px-2 bg-` + c; el.className = v;",
    "const v = `w-[${n}%]`;",
    "const v = 'w-[' + n + 'px]';",
    "const v = `bg-[${hex}]`;",
    "const v = `-mt-${n}`;",
    "const v = `-translate-x-${n}`;",
    "const v = `data-[open]:bg-${c}`;",
    "const v = `group-[.is-open]:text-${c}`;",
    "el.className = 'hover:border-' + edge;",
    "const v = 'pointer-events-' + p;",
    "const v = ['select-', s].join('');",
    "const v = 'px-2 '.concat('bg-', c);",
    "let v = 'p-2 '; v += 'text-'; v += c;",
    "const v = `bg-red-900/${a}`;",
    "const v = 'bg-red-900/' + a;",
    "const v = `${ok ? \"bg\" : \"text\"}-red-500`;",
    "const v = `${prop}-red-500`;",
    "const v = `${prop}-white/10`;",
    "const v = `w-[calc(100%-${n}px)]`;",
    "const v = `bg-[url(${src})]`;",
    "const v = `md:${cls}`;",
    "el.className = 'hover:' + cls;",
    "const v = `md:hover:${cls}`;",
    "const v = `data-[open]:${cls}`;",
])
def test_the_parts_scan_sees_each_built_utility_shape(source):
    assert _built_from_parts(source, _utility_roots())


@pytest.mark.parametrize("source", [
    "el.id = 'decision-detail-' + e.id;",
    "a.innerHTML = `<b class=\"provider-${p} usage-bar\" data-${k}=\"1\">`;",
    "fetch('/api/auth/accounts/' + id);",
    "const t = `${n} min ago`;",
    "const s = 'resets ' + when;",
    "const label = `${count} of ${total}`;",
    "el.style.setProperty('--bg-' + k, v);",
    "const v = `var(--text-${k})`;",
    "const v = '--accent-' + n;",
    "const v = `${used}/5 checks`;",
    "const v = `${h}-24h`;",
    "const v = n + '/30 days';",
    "const v = 'Error: ' + msg;",
    "const v = `Note: ${text}`;",
    "const v = 'The account was saved, but it was not made active: ' + why;",
    "const v = `The list is empty: ${hint}`;",
    "fetch('/api/text/' + id);",
    "const v = 'group-' + id;",
    "const v = 'container-' + id;",
])
def test_the_parts_scan_passes_house_and_non_class_text(source):
    assert not _built_from_parts(source, _utility_roots())


def test_the_utility_roots_cover_the_built_css():
    """The scan knows every root that the built CSS uses (pointer, select ...)."""
    roots = _utility_roots()
    for root in ("pointer", "select", "bg", "text", "w", "mt", "translate", "tabular"):
        assert root in roots, root
    for one_word in ("group", "container", "block", "hidden", "fixed", "static"):
        assert one_word not in roots, one_word


def _symbol_scope(text, name, is_function):
    """The source text that a cited symbol holds, or None when it is gone.

    A function: its body, up to the next top-level function. A constant, a
    variable or a map: its definition, up to the next blank line.
    """
    if is_function:
        m = re.search(r"(?:^|\n)\s*(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", text)
        if not m:
            return None
        end = re.search(r"\n(?:async\s+)?function\s", text[m.end():])
        return text[m.start(): m.end() + end.start()] if end else text[m.start():]
    m = re.search(r"\b(?:const|let|var)\s+" + re.escape(name) + r"\b", text)
    if not m:
        return None
    end = text.find("\n\n", m.end())
    return text[m.start(): end if end >= 0 else len(text)]


def test_every_safelisted_class_is_in_the_css():
    entries = _safelist()
    assert entries, "the safelist is empty"
    built = _built_classes()
    missing = [token for token, _ in entries if token not in built]
    assert not missing, missing
    stale = []
    for token, comment in entries:
        m = re.match(r"(\S+\.(?:js|html)) ([\w$.]+)(\(\))?(?::\s|$)", comment or "")
        if not m:
            stale.append(f"{token}: no '<file> <symbol>' citation")
            continue
        source = WEB / m.group(1)
        text = _read(source) if source.is_file() else ""
        scope = _symbol_scope(text, m.group(2).split(".")[0], bool(m.group(3)))
        if scope is None:
            stale.append(f"{token}: {m.group(2)} is not in {m.group(1)}")
        elif not re.search(r"(?<![\w:/\[-])" + re.escape(token) + r"(?![\w/\]-])", scope):
            stale.append(f"{token}: the class is not in {m.group(2)} of {m.group(1)}")
    assert not stale, "update the safelist citations:\n" + "\n".join(stale)


# A citation "<file> <symbol>": a function (name()), a constant or variable
# (name), a socket handler (on('event')) or the opening tag of a page (<tag>).
_CITE = re.compile(r"(\S+\.(?:js|html)) (on\('[\w:-]+'\)|<\w+>|[\w$]+(?:\(\))?)$")


def _cite_scope(cite):
    """The source text that a citation names, or None when it is gone."""
    m = _CITE.match(cite)
    if not m:
        return None
    source = WEB / m.group(1)
    text = _read(source) if source.is_file() else ""
    symbol = m.group(2)
    if symbol.startswith("on("):
        start = text.find(f".{symbol[:-1]}")
        if start < 0:
            return None
        end = text.find("\n});", start)
        return text[start: end if end >= 0 else len(text)]
    if symbol.startswith("<"):
        tag = re.search(r"<" + re.escape(symbol[1:-1]) + r"\b[^>]*>", text)
        return tag.group(0) if tag else None
    return _symbol_scope(text, symbol.removesuffix("()"), symbol.endswith("()"))


def test_every_fragment_and_marker_citation_is_current():
    """A line number goes stale with the next edit above it; a symbol does not.

    A fragment citation names the symbol that joins the part: the part is
    still there, followed by a join (``${`` or ``+``). A marker citation names
    the symbol that writes the class, and the test file that reads it.
    """
    stale = []
    for key, (_why, cites) in FRAGMENTS.items():
        part = key.rstrip("*")
        joined = re.compile(r"(?<![\w-])" + re.escape(part) + r"""['"`]?\s*\)?\}?\s*(?:\$\{|\+)""")
        for cite in cites:
            scope = _cite_scope(cite)
            if scope is None:
                stale.append(f"{key}: {cite} is not a current '<file> <symbol>'")
            elif not joined.search(scope):
                stale.append(f"{key}: {cite} joins no {part!r}")
    root = WEB.parents[2]
    for name, (_why, cite, reader) in MARKERS.items():
        scope = _cite_scope(cite)
        if scope is None:
            stale.append(f"{name}: {cite} is not a current '<file> <symbol>'")
        elif not re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", scope):
            stale.append(f"{name}: {cite} does not write the class")
        if reader is not None and name not in _read(root / reader):
            stale.append(f"{name}: {reader} does not read the class")
    assert not stale, "update the FRAGMENTS and MARKERS citations:\n" + "\n".join(stale)
