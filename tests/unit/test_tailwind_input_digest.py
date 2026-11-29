"""The input digest of the built Tailwind CSS (scripts/tailwind_inputs.py).

The header of jacked/data/web/css/tailwind.css records this digest, and
test_web_tailwind_build.py compares it with the inputs. The digest reads
what the build reads: the bytes of the config and the build scripts, and the
set of words in the pages and scripts that can be a class. So:

- An edit that adds no class-like word (a comment with known words, a new
  camelCase or snake_case name, a block that moves to another file) keeps
  the digest.
- An edit that adds or removes a word that can be a class changes it: in a
  class attribute, in a plain string map, with a variant, an opacity, a
  fraction, a decimal, an arbitrary value or an arbitrary property.

Each test builds a small tree in a temporary folder and never reads the real
pages.
"""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _module():
    spec = importlib.util.spec_from_file_location("tailwind_inputs", ROOT / "scripts" / "tailwind_inputs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


INPUTS = _module()

A_JS = """\
// The panel of one account.
function renderPanel(acct) {
    const tone = acct.ok ? 'text-green-400' : 'text-red-400';
    return `<div class="flex items-center gap-2 ${tone}">${acct.name}</div>`;
}
"""

B_JS = """\
function renderFooter() {
    return '<p class="text-xs text-slate-500">jacked</p>';
}
"""


def _tree(tmp_path, a_js=A_JS, b_js=B_JS):
    # newline="": the bytes on disk are the bytes of the test on every system.
    # Windows text mode would write CRLF, and a CRLF test would then add a
    # second CR.
    root = tmp_path / "repo"
    web = root / "jacked" / "data" / "web"
    (web / "js" / "vendor").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "scripts" / "build_css.sh").write_text("#!/usr/bin/env bash\necho build\n", newline="")
    (root / "scripts" / "tailwind_inputs.py").write_text("# inputs\n", newline="")
    (web / "tailwind.config.js").write_text("module.exports = { darkMode: 'class' };\n", newline="")
    (web / "index.html").write_text('<body class="bg-slate-900"><main id="content"></main></body>\n', newline="")
    (web / "js" / "a.js").write_text(a_js, newline="")
    (web / "js" / "b.js").write_text(b_js, newline="")
    (web / "js" / "vendor" / "lib.js").write_text("var vendored = 'bg-lime-300';\n", newline="")
    return root


def _digest(root):
    return INPUTS.input_digest(root)


def test_a_comment_with_known_words_keeps_the_digest(tmp_path):
    before = _digest(_tree(tmp_path / "a"))
    after = _digest(_tree(tmp_path / "b", a_js=A_JS + "// The panel of one account.\n"))
    assert after == before


def test_a_new_camel_case_or_snake_case_name_keeps_the_digest(tmp_path):
    before = _digest(_tree(tmp_path / "a"))
    edited = A_JS.replace("renderPanel(acct) {", "renderPanelBody(acct) {\n    const acct_row = acct;")
    after = _digest(_tree(tmp_path / "b", a_js=edited))
    assert after == before


def test_a_block_that_moves_to_another_file_keeps_the_digest(tmp_path):
    before = _digest(_tree(tmp_path / "a"))
    after = _digest(_tree(tmp_path / "b", a_js="", b_js=B_JS + A_JS))
    assert after == before


def test_a_new_path_or_url_keeps_the_digest(tmp_path):
    before = _digest(_tree(tmp_path / "a"))
    added = "const name = '/api/settings/swap-log'; // https://example.test/docs\n"
    after = _digest(_tree(tmp_path / "b", a_js=A_JS + added))
    assert after == before


def test_crlf_line_endings_keep_the_digest(tmp_path):
    before = _digest(_tree(tmp_path / "a"))
    root = _tree(tmp_path / "b", a_js=A_JS.replace("\n", "\r\n"))
    script = root / "scripts" / "build_css.sh"
    script.write_bytes(script.read_bytes().replace(b"\n", b"\r\n"))
    assert _digest(root) == before


def test_a_vendored_script_is_not_an_input(tmp_path):
    root = _tree(tmp_path)
    before = _digest(root)
    (root / "jacked" / "data" / "web" / "js" / "vendor" / "lib.js").write_text("var v = 'bg-fuchsia-950';\n", newline="")
    assert _digest(root) == before


@pytest.mark.parametrize(
    "added",
    [
        '<span class="bg-purple-700"></span>',
        "const colors = { info: 'bg-fuchsia-800' };",
        "el.className = 'md:grid-cols-7';",
        "const shade = 'bg-rose-900/40';",
        "const half = 'w-3/7';",
        "const pad = 'py-3.5';",
        "const box = 'w-[37px]';",
        "const mask = '[mask-type:alpha]';",
        "const strong = '!mt-7';",
        "const hover = 'hover:underline';",
        "// a class in a comment: contents",
    ],
)
def test_a_new_class_like_word_changes_the_digest(tmp_path, added):
    before = _digest(_tree(tmp_path / "a"))
    after = _digest(_tree(tmp_path / "b", a_js=A_JS + added + "\n"))
    assert after != before


def test_the_last_use_of_a_class_removed_changes_the_digest(tmp_path):
    before = _digest(_tree(tmp_path / "a"))
    after = _digest(_tree(tmp_path / "b", b_js=B_JS.replace(" text-slate-500", "")))
    assert after != before


@pytest.mark.parametrize("name", ["build_css.sh", "tailwind_inputs.py", "tailwind.config.js"])
def test_an_edit_of_the_config_or_a_build_script_changes_the_digest(tmp_path, name):
    root = _tree(tmp_path)
    before = _digest(root)
    path = root / "jacked" / "data" / "web" / name if name.endswith(".js") else root / "scripts" / name
    path.write_bytes(path.read_bytes() + b"// a comment\n")
    assert _digest(root) != before


def test_the_class_like_words_skip_names_and_split_property_chains():
    words = INPUTS.class_like_words(
        "const el = window.jackedState.accounts[0]; el.dataset.ts = 'py-1.5 w-1/2';"
    )
    assert {"py-1.5", "w-1/2", "el", "dataset", "ts", "window", "accounts"} <= words
    assert "jackedState" not in words
    assert "el.dataset.ts" not in words


def test_the_module_doctests_pass():
    import doctest

    result = doctest.testmod(INPUTS)
    assert result.attempted and not result.failed
