"""The raw TCP forward note of the remote-access card, in each kept state.

Rulings R3-b and R3-c of Task 7b fix round 3: the card claims only what
jacked read, and the state "no CLI found, but Tailscale is on this machine"
has its own lead and fix. ``_remoteAccessTcpForwardHTML`` is in
``remote-access-forward.js``. The node harness of ``test_web_js_swap_ui``
runs it. Skipped when node is not on PATH.
"""

from __future__ import annotations

import json
import re
import shutil

import pytest

from tests.unit.test_web_js_swap_ui import WEB_JS, _run_js

FORWARD_JS = WEB_JS / "components" / "remote-access-forward.js"
EM_DASH = "\u2014"
OFF = "tailscale serve --tcp=8321 off"
CLI_REASON = "jacked found no tailscale CLI, but Tailscale is on this machine"
CLI_FIELDS = {
    "cli_not_found": True,
    "cli_signs": ["tailscaled binary /usr/sbin/tailscaled", "state folder /var/lib/tailscale"],
    "cli_folders": ["/usr/local/bin", "/usr/bin", "/bin", "/snap/bin"],
    "cli_fix": "put the tailscale CLI, or a link to it, in /usr/local/bin",
}

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _code(text):
    return f'<code class="font-mono break-all">{text}</code>'


def _note(tmp_path, **fix):
    base = {"off": [OFF], "foreground": False, "by_name": False, "http_mode": "tailscale serve --bg 8321"}
    base.update(fix)
    result = _run_js(tmp_path, f"out({{ html: _remoteAccessTcpForwardHTML({json.dumps(base)}) }});", js_file=FORWARD_JS)
    return result["html"]


def _text(html):
    return re.sub(r"<[^>]+>", "", html)


# --- R3-b: no CLI found, with a sign of Tailscale --------------------------------


def test_no_cli_found_names_the_folders_and_how_to_make_the_cli_findable(tmp_path):
    html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **CLI_FIELDS)

    assert ("The last check that read the Tailscale config found a raw TCP forward of tailscale serve "
            "to this dashboard. Now jacked cannot find the tailscale CLI, so it cannot read the config again.") in html
    assert ("jacked found these signs of Tailscale on this machine: "
            f"{_code('tailscaled binary /usr/sbin/tailscaled')}, {_code('state folder /var/lib/tailscale')}.") in html
    assert ("The jacked service looks for the tailscale CLI in these folders: "
            f"{_code('/usr/local/bin')}, {_code('/usr/bin')}, {_code('/bin')}, {_code('/snap/bin')}.") in html
    assert ("To fix this, put the tailscale CLI, or a link to it, in /usr/local/bin. "
            "jacked then reads the config at the next check.") in html
    assert f"To turn off the forward, run {_code(OFF)}." in html
    assert "If Tailscale is not on this machine, remove each sign. Then jacked clears the lock at the second check." in html
    # Never the time-out fix: `tailscale serve status --json` works in the owner's shell.
    assert "make sure that" not in html
    assert "did not answer in time" not in html
    assert EM_DASH not in html


def test_no_cli_found_with_an_unreadable_store_keeps_both_true_parts(tmp_path):
    html = _note(tmp_path, off=[], kept=True, kept_reason=CLI_REASON, unreadable_store=True, **CLI_FIELDS)

    assert "jacked could not read its own saved record of a raw TCP forward" in html
    assert "The last check that read the Tailscale config found" not in html
    assert "jacked found these signs of Tailscale on this machine:" in html
    assert "To fix this, put the tailscale CLI, or a link to it, in /usr/local/bin." in html
    assert "To turn off the forward" not in html
    assert EM_DASH not in html


def test_no_cli_found_on_windows_says_to_reinstall(tmp_path):
    fields = dict(CLI_FIELDS, cli_fix="reinstall Tailscale, so that its CLI is in Program Files",
                  cli_folders=[r"C:\Windows\System32", r"C:\Windows", r"C:\Program Files\Tailscale"])
    html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **fields)

    assert "To fix this, reinstall Tailscale, so that its CLI is in Program Files." in html
    assert _code(r"C:\Program Files\Tailscale") in html


# --- R3-c: the card claims only what jacked read ---------------------------------


def test_an_unreadable_store_with_tailscale_down_claims_no_config(tmp_path):
    """F-3 and N5: jacked read no config and no record. It must not say that
    the saved Tailscale config holds a forward, or that the next check clears."""
    html = _note(tmp_path, off=[], kept=True, kept_reason="Tailscale is not running", daemon_down=True,
                 unreadable_store=True)

    assert ("jacked could not read its own saved record of a raw TCP forward of tailscale serve to this "
            "dashboard, so it counts a forward. Until a check reads the config, jacked refuses") in html
    assert "holds a raw TCP forward" not in html
    assert "clears the lock at the next check" not in html
    assert "To fix this, start Tailscale on this machine. jacked then reads the config at the next check." in html
    assert _text(html).count("until a check reads the config") == 0
    assert EM_DASH not in html


def test_tailscale_down_after_a_read_names_what_the_read_found(tmp_path):
    html = _note(tmp_path, kept=True, kept_reason="Tailscale is not running", daemon_down=True)

    assert ("The last check that read the Tailscale config found a raw TCP forward of tailscale serve to this "
            "dashboard. Tailscale is not running now, so jacked cannot read the config again.") in html
    assert f"To fix this, start Tailscale on this machine. Then run {_code(OFF)}. jacked clears the lock at the next check." in html
    assert "holds a raw TCP forward" not in html


KEPT_STATES = {
    "fresh read": {},
    "time-out": {"kept": True, "kept_reason": "the tailscale command did not answer in time"},
    "after a restart": {"kept": True, "kept_reason": "the first check after a restart has not ended"},
    "tailscale down": {"kept": True, "kept_reason": "Tailscale is not running", "daemon_down": True},
    "unreadable": {"kept": True, "kept_reason": "the saved state could not be read", "unreadable_store": True,
                   "off": []},
    "unreadable, tailscale down": {"kept": True, "kept_reason": "Tailscale is not running", "daemon_down": True,
                                   "unreadable_store": True, "off": []},
    "no CLI found": dict(CLI_FIELDS, kept=True, kept_reason=CLI_REASON),
}


@pytest.mark.parametrize("state", sorted(KEPT_STATES))
def test_no_state_says_that_the_tailscale_config_holds_a_forward(tmp_path, state):
    html = _note(tmp_path, **KEPT_STATES[state])

    assert "holds a raw TCP forward" not in html
    assert "Then, to keep remote access, use HTTP mode:" in html
    assert EM_DASH not in html


def test_the_toggle_title_is_true_in_every_state():
    source = FORWARD_JS.read_text(encoding="utf-8")
    title = re.search(r"const REMOTE_ACCESS_TCP_FORWARD_TITLE = '([^']*)';", source).group(1)

    assert title == "jacked counts a raw TCP forward of tailscale serve, so this setting is locked. The note below shows the fix."


def test_the_403_copy_and_the_switch_hint_claim_only_a_counted_forward():
    from jacked.api.remote_access import RAW_TCP_FORWARD_MESSAGE
    from jacked.api.routes.settings_remote import _TCP_FORWARD_MESSAGE

    accounts = (WEB_JS / "components" / "accounts.js").read_text(encoding="utf-8")
    hint = re.search(r'raw_tcp_forward: "([^"]*)"', accounts).group(1)

    for text in (RAW_TCP_FORWARD_MESSAGE, _TCP_FORWARD_MESSAGE, hint):
        assert "holds a raw TCP forward" not in text
        assert "counts a raw TCP forward of tailscale serve to this dashboard" in text
        assert EM_DASH not in text
