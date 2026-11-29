"""The remote-access card under a raw TCP forward of tailscale serve.

Moved from test_web_js_remote_access_ui.py.
"""

import json

import pytest

from tests.unit.test_web_js_remote_access_ui import (
    EM_DASH,
    WEB_JS,
    _run,
)


def test_index_loads_the_forward_text_before_the_card():
    index = (WEB_JS.parent / "index.html").read_text(encoding="utf-8")

    forward = index.index('src="/js/components/remote-access-forward.js"')
    assert forward < index.index('src="/js/components/remote-access.js"')


def test_no_em_dashes_in_the_forward_note_of_the_card(tmp_path):
    """The card with the raw TCP forward note, in each state of the answer
    (moved from test_no_em_dashes_in_user_facing_copy)."""
    result = _run(tmp_path, r"""
global.window.location = { hostname: 'host', port: '8321' };
const texts = [];
// The raw TCP forward note of tailscale serve, in each state of the answer.
[{}, { kept: true, kept_reason: 'the tailscale command failed' },
 { kept: true, daemon_down: true, kept_reason: 'Tailscale is not running' },
 { kept: true, unreadable_store: true, off: [] }, { by_name: true, foreground: true },
 { kept: true, cli_not_found: true, cli_signs: ['state folder /var/lib/tailscale'], cli_folders: ['/usr/local/bin'],
   cli_fix: 'put the tailscale CLI, or a link to it, in /usr/local/bin' }].forEach((extra) => {
    texts.push(renderRemoteAccessCardHTML({ enabled: true, scope: 'tailscale', editable: false,
        rawTcpForwardFix: Object.assign({ off: ['tailscale serve --tcp=8321 off'], http_mode: 'tailscale serve --bg 8321' }, extra),
        effective: { addresses: ['127.0.0.1'], tailscale_ip: null, fallback_reason: null } }));
});
out({ combined: texts.join('\n') });
""")
    combined = result["combined"]
    assert EM_DASH not in combined
    assert "sends raw TCP from your tailnet" in combined
    assert "Tailscale is not running now, so jacked cannot read the config again." in combined
    assert "jacked could not read its own saved record of a raw TCP forward" in combined
    assert "jacked cannot find the tailscale CLI" in combined
    assert "holds a raw TCP forward" not in combined
    assert "or use HTTP mode" not in combined


class TestRawTcpForward:
    """GET /api/settings/remote-access says when tailscale serve relays raw
    TCP to this port. The card copies the field into its state and shows why
    the host's own controls are locked, with the fix commands."""

    def _render(self, tmp_path, body):
        return _run(tmp_path, r"""
(async () => {
    global.window.location = { hostname: '127.0.0.1', port: '8321' };
    global.api.get = async () => (__BODY__);
    const container = __makeEl('div');
    await renderRemoteAccessCard(container);
    out({ html: container.innerHTML });
    process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""".replace("__BODY__", json.dumps(body)))

    def test_a_raw_tcp_forward_replaces_the_local_only_note(self, tmp_path):
        html = self._render(tmp_path, {
            "enabled": True, "scope": "tailscale", "editable": False,
            "effective": {"mode": "tailscale", "addresses": ["127.0.0.1"],
                          "tailscale_ip": None, "fallback_reason": None},
            "raw_tcp_forward": True, "raw_tcp_forward_relayed": True,
            "raw_tcp_forward_fix": {
                "off": ["tailscale serve --tcp=8321 off",
                        "tailscale serve --tls-terminated-tcp=443 off"],
                "http_mode": "tailscale serve --bg 8321",
            },
        })["html"]

        assert ("Tailscale serve sends raw TCP from your tailnet to this dashboard. "
                "jacked cannot tell those devices from this machine.") in html
        # Review M1: what is really refused, with remote access on or off.
        assert ("So it refuses every change that comes in through this machine, "
                "also from the browser on this machine.") in html
        assert "refuses changes from every browser" not in html
        assert "<code class=\"font-mono whitespace-nowrap\">tailscale serve --tcp=8321 off</code>" in html
        assert "tailscale serve --tls-terminated-tcp=443 off" in html
        # L-F3: HTTP mode is a second step, never an alternative to the fix.
        assert ("Then, to keep remote access, use HTTP mode: "
                "<code class=\"font-mono whitespace-nowrap\">tailscale serve --bg 8321</code>.") in html
        assert "or use HTTP mode" not in html
        # The owner is on the host: "open the dashboard on the host" is wrong here.
        assert "Open the dashboard on the host" not in html
        assert ('title="jacked cannot tell tailnet devices from this machine, so this setting is locked. '
                'The note below shows the cause and the fix."') in html
        assert 'disabled aria-disabled="true"' in html
        assert EM_DASH not in html

    @pytest.mark.parametrize(
        "reason",
        ["the tailscale command did not answer in time", "the tailscale command failed",
         "the first check after a restart has not ended", "jacked found no tailscale CLI"],
    )
    def test_a_kept_answer_names_its_reason_and_a_fix_that_reads_the_config(self, tmp_path, reason):
        """L-F3 (c): Tailscale runs here (a time-out, an error exit). The fix is
        to make the read work, never "start Tailscale"."""
        html = self._render(tmp_path, {
            "enabled": True, "scope": "all", "editable": False, "effective": None,
            "raw_tcp_forward": True, "raw_tcp_forward_kept": True, "raw_tcp_forward_relayed": True,
            "raw_tcp_forward_fix": {
                "off": ["tailscale serve --tcp=8321 off"], "foreground": False,
                "http_mode": "tailscale serve --bg 8321", "kept": True, "kept_reason": reason,
            },
        })["html"]

        assert "The last check found a raw TCP forward of tailscale serve to this dashboard." in html
        assert f"jacked could not read the tailscale serve config again ({reason}), so it keeps that answer." in html
        assert ("To fix this, make sure that <code class=\"font-mono whitespace-nowrap\">tailscale serve status --json</code> "
                "works on this machine. Then run <code class=\"font-mono whitespace-nowrap\">tailscale serve --tcp=8321 off</code>.") in html
        assert "start Tailscale" not in html
        assert "sends raw TCP" not in html
        assert EM_DASH not in html

    def test_tailscale_not_running_says_start_it_and_remove_the_forward(self, tmp_path):
        """Ruling V1 and L-F3 (a): with Tailscale down, no check can read the
        config, so the lock stays. Nothing sends raw TCP now, so the card does
        not say so (R3-c, R4-c: the card names only what the last read found)."""
        html = self._render(tmp_path, {
            "enabled": True, "scope": "tailscale", "editable": False, "effective": None,
            "raw_tcp_forward": True, "raw_tcp_forward_kept": True, "raw_tcp_forward_relayed": True,
            "raw_tcp_forward_fix": {
                "off": ["tailscale serve --tcp=8321 off"], "foreground": False, "by_name": False,
                "http_mode": "tailscale serve --bg 8321", "kept": True,
                "kept_reason": "Tailscale is not running", "daemon_down": True,
            },
        })["html"]

        assert html.count("The last check that read the Tailscale config found a raw TCP forward of tailscale "
                          "serve to this dashboard.") == 1
        assert "Tailscale is not running now, so jacked cannot read the config again." in html
        # R4-c: jacked did not read the saved config of Tailscale, so the card does not name it.
        assert "saved config" not in html
        assert ("To fix this, start Tailscale on this machine. Then run "
                "<code class=\"font-mono whitespace-nowrap\">tailscale serve --tcp=8321 off</code>. "
                "jacked clears the lock at the next check.") in html
        assert "sends raw TCP" not in html
        assert "could not read the tailscale serve config again" not in html
        assert EM_DASH not in html

    def test_a_store_that_did_not_read_says_so(self, tmp_path):
        html = self._render(tmp_path, {
            "enabled": True, "scope": "tailscale", "editable": False, "effective": None,
            "raw_tcp_forward": True, "raw_tcp_forward_kept": True, "raw_tcp_forward_relayed": True,
            "raw_tcp_forward_fix": {
                "off": [], "foreground": False, "by_name": False, "http_mode": "tailscale serve --bg 8321",
                "kept": True, "kept_reason": "the saved state could not be read", "unreadable_store": True,
            },
        })["html"]

        assert ("jacked could not read its own saved record of a raw TCP forward of tailscale serve "
                "to this dashboard, so it counts a forward. jacked keeps the lock until a check can read the "
                "serve config. Until then, it refuses") in html
        assert ("To fix this, make sure that <code class=\"font-mono whitespace-nowrap\">tailscale serve status --json</code> "
                "works on this machine.") in html
        assert "The last check found" not in html
        assert "sends raw TCP" not in html
        assert EM_DASH not in html

    def test_a_viewer_that_did_not_come_through_this_machine_sees_the_local_only_note(self, tmp_path):
        """L-F6: a direct tailnet browser can never change the setting (the
        PUT is local-only), so the forward fix is not for it."""
        html = self._render(tmp_path, {
            "enabled": True, "scope": "tailscale", "editable": False, "effective": None,
            "raw_tcp_forward": True, "raw_tcp_forward_relayed": False,
            "raw_tcp_forward_fix": {"off": ["tailscale serve --tcp=8321 off"], "foreground": False,
                                    "http_mode": "tailscale serve --bg 8321"},
        })["html"]

        assert "Open the dashboard on the host" in html
        assert "tailscale serve --tcp=8321 off" not in html
        assert "Turn off the raw TCP forward of tailscale serve to change this setting." not in html

    def test_a_viewer_that_can_be_on_the_host_sees_the_direct_address(self, tmp_path):
        """QA P1: a proxied viewer may already be on the host, so the card shows
        the 403 text that names the direct address, as note and as tooltip."""
        message = ("This request came through a proxy, or by a name that is not a loopback address, "
                   "so jacked cannot tell where it comes from and counts it as remote. To make this "
                   "change on the host, open http://localhost:8321 with no proxy between.")
        html = self._render(tmp_path, {
            "enabled": False, "scope": "tailscale", "editable": False, "effective": None,
            "raw_tcp_forward": False, "raw_tcp_forward_relayed": False, "not_direct_message": message,
        })["html"]

        assert "Open the dashboard on the host" not in html
        assert html.count("open http://localhost:8321 with no proxy between.") == 2

    def test_a_locked_scope_picker_keeps_its_contrast(self, tmp_path):
        """QA P3: opacity-60 drew the checked and the unchecked row alike and
        dimmed the warning; a locked row now keeps its colors."""
        html = self._render(tmp_path, {
            "enabled": True, "scope": "tailscale", "editable": False, "effective": None,
        })["html"]

        assert 'name="remote-access-scope"' in html
        assert "opacity-60 cursor-not-allowed" not in html.split('role="radiogroup"', 1)[1]
        assert "border-blue-500" in html
        assert "hover:border" not in html.split('role="radiogroup"', 1)[1]

    def test_a_forward_by_name_says_why_it_counts(self, tmp_path):
        """Ruling V2: jacked cannot see how Tailscale resolves the name. R4-d: a
        fresh read says so in its lead, and not where the traffic goes."""
        html = self._render(tmp_path, {
            "enabled": True, "scope": "tailscale", "editable": False, "effective": None,
            "raw_tcp_forward": True, "raw_tcp_forward_relayed": True,
            "raw_tcp_forward_fix": {"off": ["tailscale serve --tcp=443 off"], "foreground": False,
                                    "by_name": True, "http_mode": "tailscale serve --bg 8321"},
        })["html"]

        assert ("The tailscale serve config has a raw TCP forward to a host name on the dashboard port. "
                "jacked does not look up that name, so it counts the forward as one to this dashboard.") in html
        assert "sends raw TCP from your tailnet" not in html
        assert "tailscale serve --tcp=443 off" in html
        assert EM_DASH not in html

    def test_a_kept_reason_is_escaped(self, tmp_path):
        html = self._render(tmp_path, {
            "enabled": False, "scope": "tailscale", "editable": False, "effective": None,
            "raw_tcp_forward": True, "raw_tcp_forward_relayed": True,
            "raw_tcp_forward_fix": {"off": [], "foreground": False, "kept": True,
                                    "kept_reason": "<img src=x>"},
        })["html"]

        assert "<img src=x>" not in html

    def test_a_foreground_forward_says_to_stop_its_command(self, tmp_path):
        html = self._render(tmp_path, {
            "enabled": True, "scope": "tailscale", "editable": False, "effective": None,
            "raw_tcp_forward": True, "raw_tcp_forward_relayed": True,
            "raw_tcp_forward_fix": {"off": [], "foreground": True,
                                    "http_mode": "tailscale serve --bg 8321"},
        })["html"]

        assert ("To fix this on this machine, stop the <code class=\"font-mono whitespace-nowrap\">tailscale serve</code> "
                "command that runs in the foreground.") in html
        assert EM_DASH not in html

    def test_the_fix_commands_are_escaped(self, tmp_path):
        html = self._render(tmp_path, {
            "enabled": False, "scope": "tailscale", "editable": False,
            "effective": None,
            "raw_tcp_forward": True, "raw_tcp_forward_relayed": True,
            "raw_tcp_forward_fix": {"off": ["<img src=x>"], "http_mode": "<b>x</b>"},
        })["html"]

        assert "<img src=x>" not in html
        assert "<b>x</b>" not in html

    def test_no_forward_shows_no_note(self, tmp_path):
        html = self._render(tmp_path, {
            "enabled": False, "scope": "tailscale", "editable": True,
            "effective": None, "raw_tcp_forward": False, "raw_tcp_forward_fix": None,
        })["html"]

        assert "raw TCP" not in html
        assert 'disabled aria-disabled="true"' not in html
