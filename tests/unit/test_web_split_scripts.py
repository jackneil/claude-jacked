"""Each page loads a split script right where it loads the script it came from.

The JS size ratchet (tests/unit/test_module_size_ratchet.py) moves new code out
of a dashboard script into a new script of its concern. The node harnesses
load the new script by name, so they cannot see a page that does not load it.
These tests read the pages: a page that loads the old script must load the new
script too, after the old one, and before each script that needs it.
"""

import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web"
PAGES = ["index.html", "panel.html"]

# Each split script: the script that it came from, and the scripts that call
# it at load time or that must see it first (empty when nothing calls it
# before DOMContentLoaded).
SPLITS = {
    "/js/accounts-gate.js": ("/js/app.js", ()),
    "/js/components/sidebar.js": ("/js/app.js", ()),
    "/js/account-push.js": ("/js/websocket.js", ()),
    "/js/usage-card-patch.js": ("/js/websocket.js", ()),
    "/js/components/usage-windows.js": ("/js/components/usage.js", ("/js/components/panel.js",)),
    "/js/components/panel-controls.js": ("/js/components/panel.js", ()),
    "/js/components/account-status.js": ("/js/components/accounts.js", ()),
    "/js/components/account-identity.js": ("/js/components/accounts.js", ()),
    "/js/components/account-menu.js": ("/js/components/accounts.js", ()),
    "/js/components/account-switch-hint.js": ("/js/components/accounts.js", ()),
    "/js/components/auto-swap-pause.js": ("/js/components/auto-swap.js", ()),
    "/js/components/decision-detail.js": ("/js/components/auto-swap.js", ()),
    "/js/components/swap-log.js": ("/js/components/auto-swap.js", ()),
    "/js/components/installations-lessons.js": ("/js/components/installations.js", ()),
    "/js/components/add-account-modal.js": ("/js/components/account-actions.js", ()),
    "/js/components/codex-daemon.js": ("/js/components/account-actions.js", ()),
    "/js/components/alert-stack.js": ("/js/app.js", ()),
    "/js/components/command-palette.js": ("/js/app.js", ()),
    "/js/components/accounts-polish.js": ("/js/components/accounts.js", ()),
    "/js/components/appearance-controls.js": ("/js/components/settings.js", ()),
}


def page_scripts(page):
    """The src of each script tag of a page, in page order."""
    return re.findall(r'<script[^>]*\ssrc="([^"]+)"', (WEB / page).read_text(encoding="utf-8"))


@pytest.mark.parametrize("page", PAGES)
@pytest.mark.parametrize("script", sorted(SPLITS))
def test_a_page_that_loads_the_old_script_loads_the_split_script_after_it(page, script):
    old, before = SPLITS[script]
    scripts = page_scripts(page)
    if old not in scripts:
        assert script not in scripts, f"{page} loads {script} but not {old}"
        return
    assert scripts.count(script) == 1, f"{page} must load {script} once"
    assert scripts.index(old) < scripts.index(script), f"{page} loads {script} before {old}"
    for later in before:
        if later in scripts:
            assert scripts.index(script) < scripts.index(later), f"{page} loads {later} before {script}"


def test_each_split_script_exists():
    for script, (old, _) in SPLITS.items():
        assert (WEB / script.lstrip("/")).is_file(), script
        assert (WEB / old.lstrip("/")).is_file(), old


def test_the_page_reader_sees_the_scripts_of_each_page():
    """A wrong pattern would read no scripts, and every case would pass."""
    assert "/js/app.js" in page_scripts("index.html")
    assert "/js/components/panel.js" in page_scripts("panel.html")
