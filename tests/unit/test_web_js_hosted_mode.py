"""The dashboard inside another app's window (``jacked webux --hosted``).

The server marks the page (``<html data-hosted="1">``), and ``/api/version``
says ``hosted``. Node runs one script: the stubs below, then the real scripts,
as a page loads them. The nav links are the ones of the real index.html, so a
page added there is covered here.
"""

import json
import re
import shutil
from pathlib import Path

import pytest

from tests._node_page_harness import node_program, run_node

WEB = Path(__file__).resolve().parents[2] / "jacked" / "data" / "web"
SOURCES = [
    WEB / "js" / "app.js",
    WEB / "js" / "components" / "header.js",
    WEB / "js" / "components" / "command-palette.js",
    WEB / "js" / "components" / "account-switch-hint.js",
]
ALL_PAGES = ["accounts", "installations", "settings", "logs", "analytics"]

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

_STUBS = r"""
const links = __ROUTES__.map((route) => {
    const classes = new Set(['nav-link', 'flex']);
    const toggle = (c, on) => (on ? classes.add(c) : classes.delete(c));
    return { route, classes, getAttribute: () => route, classList: { toggle } };
});
const versionInfo = { innerHTML: '' };
global.document = {
    documentElement: { dataset: __MARK__ },
    addEventListener() {}, querySelector: () => null,
    querySelectorAll: (sel) => (sel === '.nav-link' ? links : []),
    getElementById: (id) => (id === 'version-info' ? versionInfo : null),
};
global.localStorage = { getItem: () => null, setItem() {} };
global.window = { location: { hash: '' }, addEventListener() {} };
global.escapeHtml = (s) => String(s);
const requests = [];
const versionAnswer = __VERSION__;
global.fetch = async (path, opts) => {
    requests.push(opts.method + ' ' + path);
    return { ok: true, status: 200, json: async () => versionAnswer };
};
"""

_SNIPPET = r"""
const drawn = () => {
    const routes = {};
    for (const { route } of links) { window.location.hash = '#' + route; routes[route] = getRoute(); }
    return {
        shown: links.filter((l) => !l.classes.has('hidden')).map((l) => l.route), routes,
        palette: buildPaletteCommands().filter((c) => c.hint === 'Navigate').map((c) => c.label),
    };
};
const atLoad = drawn();
await loadVersion();
await startUpgrade();
const hints = {};
for (const reason of ['remote_access_off', 'outside_scope', 'none', 'not_direct', 'raw_tcp_forward']) {
    window.jackedState.credentialActivationReason = reason;
    hints[reason] = credentialSwitchHint();
}
out({ atLoad, ...drawn(), header: versionInfo.innerHTML, requests, hints });
"""


def _page(tmp_path, version, mark=None):
    routes = re.findall(r'data-route="([a-z]+)"', (WEB / "index.html").read_text(encoding="utf-8"))
    assert routes == ALL_PAGES
    stubs = _STUBS.replace("__ROUTES__", json.dumps(routes)).replace("__VERSION__", json.dumps(version))
    stubs = stubs.replace("__MARK__", json.dumps(mark or {}))
    scripts = "\n;\n".join(path.read_text(encoding="utf-8") for path in SOURCES)
    return run_node(tmp_path, node_program(stubs + scripts, _SNIPPET), "hosted.js")


OUTDATED = {"current": "1.0.0", "latest": "2.0.0", "outdated": True}
HOSTED_VIEW = {
    "shown": ["accounts", "analytics"],
    "routes": {route: "analytics" if route == "analytics" else "accounts" for route in ALL_PAGES},
    "palette": ["Go to Accounts", "Go to Analytics"],
}


def _view(page):
    return {key: page[key] for key in HOSTED_VIEW}


def test_a_hosted_dashboard_shows_accounts_and_analytics_and_never_upgrades(tmp_path):
    page = _page(tmp_path, {**OUTDATED, "hosted": True})

    assert _view(page) == HOSTED_VIEW
    assert "v1.0.0" in page["header"] and "<button" not in page["header"]
    assert page["requests"] == ["GET /api/version"]


def test_a_marked_page_hides_the_other_pages_before_the_version_answer(tmp_path):
    """/api/version can take seconds on a cold cache, and the links of the
    hidden pages showed for that long."""
    page = _page(tmp_path, {**OUTDATED, "hosted": True}, mark={"hosted": "1"})

    assert _view(page["atLoad"]) == HOSTED_VIEW
    assert _view(page) == HOSTED_VIEW


def test_the_hosted_hints_have_the_words_of_the_server_and_no_settings_page(tmp_path):
    """The hints of the normal page point to Settings, which a hosted one hides."""
    from jacked.api.remote_access import HOSTED_REMOTE_MESSAGE, RAW_TCP_FORWARD_HOSTED_FIX

    hints = _page(tmp_path, {**OUTDATED, "hosted": True})["hints"]

    for reason in ("remote_access_off", "outside_scope", "none"):  # none: an older server
        assert hints[reason] == HOSTED_REMOTE_MESSAGE
    assert hints["raw_tcp_forward"].endswith(RAW_TCP_FORWARD_HOSTED_FIX)
    # accounts.js puts a hint in a title attribute.
    assert not any("Settings" in hint or '"' in hint for hint in hints.values())


@pytest.mark.parametrize("flag", [{}, {"hosted": False}], ids=["older-server", "not-hosted"])
def test_the_normal_dashboard_keeps_every_page_and_the_upgrade(tmp_path, flag):
    page = _page(tmp_path, {**OUTDATED, **flag})

    for view in (page["atLoad"], page):
        assert view["shown"] == ALL_PAGES
        assert view["routes"] == {route: route for route in ALL_PAGES}
        assert len(view["palette"]) == len(ALL_PAGES)
    assert 'id="version-upgrade-btn"' in page["header"] and 'id="version-refresh-btn"' in page["header"]
    assert page["requests"] == ["GET /api/version", "POST /api/upgrade"]
    for reason in ("remote_access_off", "outside_scope", "none", "raw_tcp_forward"):
        assert "Settings > Advanced" in page["hints"][reason]
