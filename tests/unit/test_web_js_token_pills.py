"""Codex accounts render a single signed-in pill — not the Claude Usage/CC pills.

Regression for: a Codex card showed "Usage Token · invalid" + a "CC Token · add"
prompt, both of which are Claude-specific and meaningless for Codex.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

TOKEN_PILLS = (
    Path(__file__).resolve().parents[2]
    / "jacked" / "data" / "web" / "js" / "components" / "token-pills.js"
)

UTILS_JS = TOKEN_PILLS.parents[1] / "utils.js"
PILLS_CSS = TOKEN_PILLS.parents[2] / "css" / "token-pills.css"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def sources_text(paths):
    """The scripts in page order as one text: one eval, one scope, as on the page."""
    return "\n;\n".join(p.read_text(encoding="utf-8") for p in paths)


def _render(tmp_path, acct):
    # utils.js loads before token-pills.js on the page, so the pills read the
    # token clock (accountTokenClock). Its escapeHtml needs a DOM: the string
    # stub replaces it after the eval.
    sources = [UTILS_JS, TOKEN_PILLS]
    program = (
        "global.escapeHtml=(s)=>String(s==null?'':s)"
        ".replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')"
        ".replace(/\"/g,'&quot;');\n"
        f"eval({json.dumps(sources_text(sources))});\n"
        "escapeHtml = global.escapeHtml;\n"
        f"process.stdout.write('\\n'+JSON.stringify(renderTokenPills({json.dumps(acct)}))+'\\n');\n"
    )
    script = tmp_path / "h.js"
    script.write_text(program)
    proc = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads([ln for ln in proc.stdout.splitlines() if ln.strip()][-1])


def _text(html):
    """What the pills say, whatever spans the words sit in."""
    return re.sub(r"<[^>]+>", "", html)


def test_node_syntax_check():
    proc = subprocess.run(["node", "--check", str(TOKEN_PILLS)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_codex_valid_renders_signed_in_only(tmp_path):
    html = _render(tmp_path, {"provider": "codex", "validation_status": "valid",
                              "id": 2, "email": "x@x.com"})
    assert "signed in" in html
    assert "Usage Token" not in _text(html)  # no Anthropic token pill
    assert "CC Token" not in _text(html)     # no Claude Code token pill


def test_codex_invalid_renders_relogin(tmp_path):
    html = _render(tmp_path, {"provider": "codex", "validation_status": "invalid",
                              "id": 2, "email": "x@x.com"})
    assert "re-login" in html
    assert "Usage Token" not in _text(html) and "CC Token" not in _text(html)


def test_codex_invalid_relogin_is_a_button_for_that_account(tmp_path):
    """The re-login label used to be a span. Clicking it did nothing."""
    html = _render(tmp_path, {"provider": "codex", "validation_status": "invalid",
                              "id": 2, "email": "x@x.com"})
    assert 'data-action="relogin"' in html
    assert 'data-provider="codex"' in html
    assert 'data-account-id="2"' in html
    assert "<button" in html


def test_claude_still_renders_usage_and_cc_pills(tmp_path):
    html = _render(tmp_path, {
        "provider": "claude", "validation_status": "valid", "id": 1,
        "email": "c@x.com", "expires_in_seconds": 999999, "is_expired": False,
        "has_refresh_token": True, "has_cc_token": True, "cc_expires_at": 9999999999,
        "has_cc_refresh_token": True, "cc_needs_auth": False,
    })
    assert "Usage Token" in _text(html) and "CC Token" in _text(html)


@pytest.mark.parametrize("state, full, short, names", [
    ({"has_refresh_token": True, "has_cc_token": True, "has_cc_refresh_token": True},
     ["Usage Token· valid", "CC Token· valid"], ["Usage· valid", "CC· valid"], []),
    ({"validation_status": "invalid", "has_cc_token": False},
     ["Usage Token· re-auth›", "CC Token· add›"], ["Usage· re-auth›", "CC· add›"],
     ["Re-auth Usage Token for c@x.com", "Add CC token for c@x.com"]),
    ({"has_refresh_token": True, "has_cc_token": True, "cc_needs_auth": True},
     ["Usage Token· valid", "CC Token· re-auth›"], ["Usage· valid", "CC· re-auth›"],
     ["Re-auth CC token for c@x.com"]),
])
def test_a_narrow_card_drops_only_the_word_token(tmp_path, state, full, short, names):
    """The dot, the state word and the accessible name stay in every state."""
    html = _render(tmp_path, {"provider": "claude", "validation_status": "valid", "id": 1,
                              "email": "c@x.com", **state})
    pills = re.split(r'(?=<(?:span|button)[^>]* class="token-pill[ "])', html)[1:]
    assert [_text(p) for p in pills] == full
    assert [_text(p.replace('<span class="pill-label-word"> Token</span>', "")) for p in pills] == short
    assert all('class="pill-dot ' in p for p in pills)
    assert re.findall(r'aria-label="([^"]+)"', html) == names


def test_the_hidden_word_is_still_there_for_a_screen_reader():
    """display: none (or visibility: hidden) takes the word out of the
    accessible name: a healthy pill is a plain span with no aria-label."""
    css = PILLS_CSS.read_text(encoding="utf-8")
    query, rule = re.search(r"(@[^{]+)\{[^@]*?\.pill-label-word \{([^}]*)\}", css).groups()
    assert query.startswith("@container"), "the width of the card decides, not the window"
    assert "clip-path" in rule and "display" not in rule and "visibility" not in rule


def test_grok_renders_its_own_signed_in_pill(tmp_path):
    """A Grok row stores a far-future marker expiry. The Claude pills would
    read it as a usage token valid for decades."""
    html = _render(tmp_path, {"provider": "grok", "validation_status": "valid",
                              "id": 3, "email": "g@x.com", "expires_in_seconds": 2_000_000_000})
    assert "signed in" in html and "Signed in to Grok" in html
    assert "Usage Token" not in _text(html) and "CC Token" not in _text(html)
    assert "Codex" not in html


def test_grok_invalid_points_at_the_grok_reauth(tmp_path):
    html = _render(tmp_path, {"provider": "grok", "validation_status": "invalid",
                              "id": 3, "email": "g@x.com"})
    assert "re-login" in html and "Grok" in html and "codex login" not in html


def test_antigravity_renders_its_own_signed_in_pill(tmp_path):
    html = _render(tmp_path, {"provider": "antigravity", "validation_status": "valid",
                              "id": 4, "email": "a@gmail.com", "expires_in_seconds": 2_000_000_000})
    assert "signed in" in html and "Signed in to Antigravity" in html
    assert "Usage Token" not in _text(html) and "CC Token" not in _text(html)


def test_antigravity_invalid_points_at_reauth(tmp_path):
    html = _render(tmp_path, {"provider": "antigravity", "validation_status": "invalid",
                              "id": 4, "email": "a@gmail.com"})
    assert "re-login" in html and "Antigravity" in html and "codex login" not in html
