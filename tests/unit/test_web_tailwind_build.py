"""The dashboard ships prebuilt Tailwind CSS, not the in-browser compiler.

The Play runtime compiled CSS inside each tab and added about 40 MB to it.
scripts/build_css.sh now builds jacked/data/web/css/tailwind.css once, with
the standalone CLI that its hash pins. These tests prove three things:

- No page loads the runtime, and the built file is the last style in <head>,
  so Tailwind still wins ties against the house stylesheets.
- The committed CSS matches its inputs (the config, the build scripts, and
  the class-like words of the pages and the scripts; the digest tests are in
  test_tailwind_input_digest.py).
- The build script refuses a CLI whose SHA-256 it does not list.

The class checks (each class has a rule, no utility is built from parts, the
safelist citations) are in test_web_tailwind_classes.py.
"""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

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



# ---------------------------------------------------------------------------
# The input digest that the CSS header records
# ---------------------------------------------------------------------------


def input_digest():
    """The digest of every build input, from the file that build_css.sh runs."""
    spec = importlib.util.spec_from_file_location("tailwind_inputs", ROOT / "scripts" / "tailwind_inputs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.input_digest(ROOT)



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
