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

import functools
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests._js_class_lexer import GLUED_PARTS, UTILITY_ROOTS, VARIANTS, Lexer, bare_utility, js_class_tokens, utility_parts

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


def _html_class_tokens(page):
    """Class tokens of a page: its static class attributes and its inline scripts."""
    text = _read(page)
    static = re.sub(r"<script\b[^>]*>.*?</script>", "", text, flags=re.S | re.I)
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


# ---------------------------------------------------------------------------
# The input digest that the CSS header records
# ---------------------------------------------------------------------------


def input_digest():
    """The digest of every build input, from the file that build_css.sh runs."""
    spec = importlib.util.spec_from_file_location("tailwind_inputs", ROOT / "scripts" / "tailwind_inputs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.input_digest(ROOT)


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
    if not m or m.group(1) != "3.4.17":
        pytest.fail("tailwind.css has no build header: run scripts/build_css.sh", pytrace=False)
    # No digest in the message: a digest pasted into the header must not make
    # a stale body pass. Only a real rebuild writes a correct header.
    if m.group(2) != input_digest():
        pytest.fail("tailwind.css is stale: run scripts/build_css.sh and commit the CSS", pytrace=False)


def _bash():
    """The bash that runs build_css.sh, or None.

    On Windows this is Git Bash, found from `git --exec-path`
    (<Git>/mingw64/libexec/git-core). The bash on PATH there can be the
    System32 WSL launcher, which runs a different system.
    """
    if sys.platform != "win32":
        return shutil.which("bash")
    git = shutil.which("git")
    if not git:
        return None
    exec_path = subprocess.run([git, "--exec-path"], capture_output=True, text=True, check=False).stdout.strip()
    if not exec_path:
        return None
    git_root = Path(exec_path).parents[2]
    for candidate in (git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe"):
        if candidate.is_file():
            return str(candidate)
    return None


def _posix(path):
    """A path that bash reads on every OS (Git Bash takes C:/x/y)."""
    return Path(path).as_posix()


def _copy_of_the_tree(tmp_path):
    """A copy of the build inputs, so a test run never writes the real CSS."""
    tree = tmp_path / "repo"
    shutil.copytree(WEB, tree / "jacked" / "data" / "web")
    (tree / "scripts").mkdir()
    shutil.copy2(SCRIPT, tree / "scripts" / "build_css.sh")
    shutil.copy2(ROOT / "scripts" / "tailwind_inputs.py", tree / "scripts" / "tailwind_inputs.py")
    return tree


def test_a_rebuild_with_the_pinned_cli_gives_the_committed_css(tmp_path):
    """The CSS body is what the pinned CLI makes from the inputs.

    It runs where TAILWIND_CLI names the downloaded v3.4.17 CLI (the hosted
    ubuntu job fetches it with build_css.sh --fetch-cli). The suite itself
    downloads nothing. Other runs skip it with a reason. With
    JACKED_REQUIRE_TAILWIND_REBUILD=1, a missing CLI or a missing bash fails
    the test, so the CI step cannot pass without the rebuild.
    """
    required = os.environ.get("JACKED_REQUIRE_TAILWIND_REBUILD") == "1"
    cli = os.environ.get("TAILWIND_CLI")
    if not cli or not Path(cli).is_file():
        if required:
            pytest.fail("JACKED_REQUIRE_TAILWIND_REBUILD=1, but TAILWIND_CLI names no file", pytrace=False)
        pytest.skip("set TAILWIND_CLI to the downloaded v3.4.17 CLI to rebuild")
    bash = _bash()
    if bash is None:
        if required:
            pytest.fail("JACKED_REQUIRE_TAILWIND_REBUILD=1, but no bash runs build_css.sh", pytrace=False)
        pytest.skip("no bash to run build_css.sh")
    tree = _copy_of_the_tree(tmp_path)
    proc = subprocess.run(
        [bash, _posix(tree / "scripts" / "build_css.sh")],
        capture_output=True, text=True, env={**os.environ, "TAILWIND_CLI": _posix(cli)}, timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    rebuilt = (tree / "jacked" / "data" / "web" / "css" / "tailwind.css").read_bytes()
    if rebuilt.replace(b"\r\n", b"\n") != CSS.read_bytes().replace(b"\r\n", b"\n"):
        pytest.fail("tailwind.css is not what the pinned CLI builds: run scripts/build_css.sh", pytrace=False)


# Classes with no rule on purpose, each with the reason.
MARKERS = {
    "dark": "index.html: the darkMode: 'class' switch; no dark: variant is in use",
    "account-menu-item": "read by tests/unit/test_web_js_accounts_rerender_gate.py",
    "reset-caption": "read by tests/unit/test_web_js_panel.py",
    "reset-text": "read by tests/unit/test_web_js_plan_windows.py",
    "pack-status": "js/components/settings.js:903, a marker with no rule and no reader",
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
    "provider-*": "provider-claude, -codex, -grok: house rules (panel.html); util/provider.js:66 and :77",
    "provider-**": "accounts.js:554 and panel.js:152: provider-<name>, then ' opacity-60' or ' is-active'",
    "claude*": "panel.js:168: the 'claude' default of provider-${...}, then ' is-active'",
    "has-rail*": "panel.js:179: has-rail, then ' has-active' (house rules in panel.html)",
    "flex-1**": "usage.js:151 and :167: flex-1, then ' opacity-60' and ' opacity-40' (safelisted)",
    "break-all*": "logs-server.js:186: break-all, then ' hidden' (safelisted)",
    "status-*": "usage-card-patch.js:56: status-checking, -done, -failed, -queued (style.css)",
    "usage-*": "websocket.js:393: usage-checking, -done, -failed (style.css)",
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
    assert '"${1:-}" = "--fetch-cli"' in text, "CI fetches the pinned CLI with --fetch-cli"


def _in_ci():
    """True on a CI runner. GitHub sets CI=true; "", "0" and "false" are not CI."""
    return os.environ.get("CI", "").strip().lower() not in ("", "0", "false")


def test_the_build_script_refuses_a_cli_it_does_not_pin(tmp_path):
    """The fake CLI never has to execute: the script must refuse it first.

    A run without bash skips this test with a reason, except in CI (the CI
    variable is set): there, a missing bash (Git Bash on Windows) fails the
    test, so the Windows leg cannot hide it as one more skip.
    """
    bash = _bash()
    if bash is None:
        if _in_ci():
            pytest.fail("CI is set, but no bash (Git Bash on Windows) runs build_css.sh", pytrace=False)
        pytest.skip("no bash (Git Bash on Windows) to run build_css.sh")
    tree = _copy_of_the_tree(tmp_path)
    out = tree / "jacked" / "data" / "web" / "css" / "tailwind.css"
    before = out.read_bytes()
    fake = tmp_path / "tailwindcss"
    marker = tmp_path / "ran"
    fake.write_bytes(f"#!/bin/sh\ntouch '{_posix(marker)}'\n".encode())
    fake.chmod(0o755)
    proc = subprocess.run(
        [bash, _posix(tree / "scripts" / "build_css.sh")],
        capture_output=True, text=True, env={**os.environ, "TAILWIND_CLI": _posix(fake)}, timeout=60,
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
    # The inline <style> of each page that loads tailwind.css shares its cascade.
    linking = [page for page in _pages() if "/css/tailwind.css" in _read(page)]
    assert linking, "no page links tailwind.css: the test reads the wrong pages"
    for page in linking:
        house |= keyframes("\n".join(_page_parts(page).css))
    assert tailwind, "the built CSS has no keyframes: the test reads the wrong file"
    assert not tailwind & house


def test_the_css_keeps_the_safari_text_decoration_prefixes():
    """Safari has no unprefixed text-decoration-style (caniuse, text-decoration,
    note 2). Without the -webkit- longhand a dotted underline draws solid."""
    rules = dict(re.findall(r"\n(\.[\w-]+) \{([^}]*)\}", _read(CSS)))
    assert "-webkit-text-decoration-style: dotted" in rules[".decoration-dotted"]
    assert "-webkit-text-decoration-line: underline" in rules[".underline"]
    assert 'export BROWSERSLIST="defaults, safari >= 12"' in _read(SCRIPT)


def _outcome(test, *args):
    """("fail" | "skip" | "pass", message) of a test body.

    A skip inside the body must not escape as a skip of the calling test:
    that would hide the very defect these tests pin.
    """
    try:
        test(*args)
    except pytest.fail.Exception as exc:
        return "fail", str(exc)
    except pytest.skip.Exception as exc:
        return "skip", str(exc)
    return "pass", ""


@pytest.mark.parametrize("value", ["true", "1", "TRUE"])
def test_a_missing_bash_fails_the_refusal_test_in_ci(monkeypatch, tmp_path, value):
    monkeypatch.setattr(sys.modules[__name__], "_bash", lambda: None)
    monkeypatch.setenv("CI", value)
    kind, message = _outcome(test_the_build_script_refuses_a_cli_it_does_not_pin, tmp_path)
    assert (kind, "no bash" in message) == ("fail", True), (kind, message)


@pytest.mark.parametrize("value", [None, "", "0", "false", "False"])
def test_a_missing_bash_skips_the_refusal_test_outside_ci(monkeypatch, tmp_path, value):
    monkeypatch.setattr(sys.modules[__name__], "_bash", lambda: None)
    if value is None:
        monkeypatch.delenv("CI", raising=False)
    else:
        monkeypatch.setenv("CI", value)
    kind, message = _outcome(test_the_build_script_refuses_a_cli_it_does_not_pin, tmp_path)
    assert (kind, "no bash" in message) == ("skip", True), (kind, message)


def test_a_missing_bash_fails_the_required_rebuild(monkeypatch, tmp_path):
    cli = tmp_path / "tailwindcss"
    cli.write_bytes(b"not run")
    monkeypatch.setattr(sys.modules[__name__], "_bash", lambda: None)
    monkeypatch.setenv("TAILWIND_CLI", str(cli))
    monkeypatch.setenv("JACKED_REQUIRE_TAILWIND_REBUILD", "1")
    kind, message = _outcome(test_a_rebuild_with_the_pinned_cli_gives_the_committed_css, tmp_path)
    assert (kind, "no bash" in message) == ("fail", True), (kind, message)
