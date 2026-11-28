"""The raw TCP forward note of the remote-access card, in each kept state.

Rulings R3-b and R3-c of Task 7b fix round 3, and R4-b to R4-e of round 4:
the card claims only what jacked read, the state "no CLI found" has its own
lead and fix, the files that jacked found are kept apart from the paths that
it could not check, and when two causes hold, the card names both.
``_remoteAccessTcpForwardHTML`` is in ``remote-access-forward.js``. The node
harness of ``test_web_js_swap_ui`` runs it. Skipped when node is not on PATH.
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
HTTP_MODE = "Then, to keep remote access, use HTTP mode:"
NOT_INSTALLED = "If Tailscale is not on this machine"
CLI_REASON = "jacked found no tailscale CLI, and it cannot prove that Tailscale is not on this machine"
CLI_FIELDS = {
    "cli_not_found": True,
    "cli_signs": ["tailscaled binary /usr/sbin/tailscaled", "state folder /var/lib/tailscale"],
    "cli_unchecked": [],
    "cli_folders": ["/usr/local/bin", "/usr/bin", "/bin", "/snap/bin"],
    "cli_fix": "put the tailscale CLI, or a link to it, in /usr/local/bin",
}
TAIL = "jacked keeps the lock until a check can read the serve config. Until then, it refuses"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _code(text):
    return f'<code class="font-mono break-all">{text}</code>'


def _fix(**fields):
    base = {"off": [OFF], "foreground": False, "by_name": False, "http_mode": "tailscale serve --bg 8321"}
    base.update(fields)
    return base


def _note(tmp_path, **fields):
    result = _run_js(tmp_path, f"out({{ html: _remoteAccessTcpForwardHTML({json.dumps(_fix(**fields))}) }});", js_file=FORWARD_JS)
    return result["html"]


def _text(html):
    return re.sub(r"<[^>]+>", "", html)


# --- R3-b and R4-b: no CLI found ----------------------------------------------------


def test_no_cli_found_names_the_folders_and_how_to_make_the_cli_findable(tmp_path):
    html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **CLI_FIELDS)

    assert ("The last check that read the Tailscale config found a raw TCP forward of tailscale serve "
            "to this dashboard. Now jacked cannot find the tailscale CLI, so it cannot read the config again.") in html
    assert ("jacked found these Tailscale files on this machine: "
            f"{_code('tailscaled binary /usr/sbin/tailscaled')}, {_code('state folder /var/lib/tailscale')}.") in html
    # Round 4, addition 1: the card names the constant folders of the jacked service.
    assert ("The jacked service looks for the tailscale CLI in these folders: "
            f"{_code('/usr/local/bin')}, {_code('/usr/bin')}, {_code('/bin')}, {_code('/snap/bin')}. "
            "When you start jacked from a terminal, it also looks in the folders of the PATH of that terminal.") in html
    assert ("To fix this, put the tailscale CLI, or a link to it, in /usr/local/bin. "
            "jacked then reads the config at the next check.") in html
    assert f"To turn off the forward, run {_code(OFF)}." in html
    assert ("If Tailscale is not on this machine, remove each Tailscale file that jacked found. "
            "Then jacked clears the lock at the second check.") in html
    # R4-e: HTTP mode follows the fix of the cause, before the branch for no Tailscale.
    assert html.index(HTTP_MODE) < html.index(NOT_INSTALLED)
    # Never the time-out fix: `tailscale serve status --json` works in the owner's shell.
    assert "make sure that" not in html
    assert "did not answer in time" not in html
    assert "jacked looks for the tailscale CLI" not in html  # the folders are the service's, not this process's
    assert EM_DASH not in html


def test_a_path_that_jacked_could_not_check_is_not_a_found_file(tmp_path):
    """L-1: an error is a path that jacked could not check, with its own fix."""
    fields = dict(CLI_FIELDS, cli_signs=[], cli_unchecked=["LocalAPI socket /run/tailscale/tailscaled.sock (PermissionError)"])
    html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **fields)

    assert f"jacked could not check these paths: {_code('LocalAPI socket /run/tailscale/tailscaled.sock (PermissionError)')}." in html
    assert "jacked found these Tailscale files" not in html
    assert "To let jacked check a path, give the user that runs jacked read access to the folder of that path." in html
    assert "remove each Tailscale file" not in html  # nothing was found


def test_no_cli_found_with_an_unreadable_store_names_both_causes(tmp_path):
    """L-4 (a), ruling R4-e: the unreadable record first, then the missing CLI."""
    html = _note(tmp_path, off=[], kept=True, kept_reason=CLI_REASON, unreadable_store=True, **CLI_FIELDS)

    assert ("jacked could not read its own saved record of a raw TCP forward of tailscale serve to this dashboard, "
            "so it counts a forward. jacked also cannot find the tailscale CLI, so no check can read the config.") in html
    assert "The last check that read the Tailscale config found" not in html
    assert "jacked found these Tailscale files on this machine:" in html
    assert "To fix this, put the tailscale CLI, or a link to it, in /usr/local/bin." in html
    assert "To turn off the forward" not in html
    assert EM_DASH not in html


def test_no_cli_found_on_windows_says_to_reinstall(tmp_path):
    fields = dict(CLI_FIELDS, cli_fix="reinstall Tailscale, so that its CLI is in Program Files",
                  cli_folders=[r"C:\Windows\System32", r"C:\Windows", r"C:\Program Files\Tailscale"])
    html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **fields)

    assert "To fix this, reinstall Tailscale, so that its CLI is in Program Files." in html
    assert _code(r"C:\Program Files\Tailscale") in html


# --- R3-c, R4-c, R4-d: the card claims only what jacked read -------------------------


def test_an_unreadable_store_with_tailscale_down_claims_no_config(tmp_path):
    """F-3, N5, R4-e: jacked read no config and no record. Both causes show."""
    html = _note(tmp_path, off=[], kept=True, kept_reason="Tailscale is not running", daemon_down=True,
                 unreadable_store=True)

    assert ("jacked could not read its own saved record of a raw TCP forward of tailscale serve to this "
            "dashboard, so it counts a forward. Tailscale is not running now, so no check can read the config.") in html
    assert TAIL in html
    assert "holds a raw TCP forward" not in html
    assert "clears the lock at the next check" not in html
    assert "To fix this, start Tailscale on this machine. jacked then reads the config at the next check." in html
    assert EM_DASH not in html


def test_tailscale_down_after_a_read_names_only_what_the_read_found(tmp_path):
    """R4-c (COPY-1, L-2): jacked did not read the saved config of Tailscale."""
    html = _note(tmp_path, kept=True, kept_reason="Tailscale is not running", daemon_down=True)

    assert ("The last check that read the Tailscale config found a raw TCP forward of tailscale serve to this "
            "dashboard. Tailscale is not running now, so jacked cannot read the config again.") in html
    assert TAIL in html
    assert "saved config" not in html
    assert f"To fix this, start Tailscale on this machine. Then run {_code(OFF)}. jacked clears the lock at the next check." in html


def test_a_foreground_forward_with_tailscale_down_claims_no_saved_config(tmp_path):
    html = _note(tmp_path, off=[], foreground=True, kept=True, kept_reason="Tailscale is not running", daemon_down=True)

    assert "keeps the forward in its saved config" not in html
    assert f"Then stop each {_code('tailscale serve')} command that still runs in the foreground." in html
    assert "jacked then reads the config at the next check." in html
    assert EM_DASH not in html


def test_a_fresh_forward_to_a_host_name_does_not_say_where_the_traffic_goes(tmp_path):
    """R4-d (L-3): jacked does not look up the name (ruling V2)."""
    html = _note(tmp_path, by_name=True)

    assert "sends raw TCP from your tailnet to this dashboard" not in html
    assert ("The tailscale serve config has a raw TCP forward to a host name on the dashboard port. jacked does "
            "not look up that name, so it counts the forward as one to this dashboard.") in html
    assert html.count("host name") == 1  # no second host-name sentence


def test_the_toggle_title_is_true_in_every_state():
    source = FORWARD_JS.read_text(encoding="utf-8")
    title = re.search(r"const REMOTE_ACCESS_TCP_FORWARD_TITLE = '([^']*)';", source).group(1)

    assert title == "jacked counts a raw TCP forward of tailscale serve, so this setting is locked. The note below shows the fix."


# --- Every state at once (L-4 test) ---------------------------------------------------

_CROSS = r"""
const OFF = 'tailscale serve --tcp=8321 off';
const causes = {
    none: {},
    'time-out': { kept_reason: 'the tailscale command did not answer in time' },
    'tailscale down': { kept_reason: 'Tailscale is not running', daemon_down: true },
    'no CLI': Object.assign({ kept_reason: 'no CLI' }, __CLI__),
};
const rows = [];
for (const kept of [false, true]) for (const unreadable of [false, true]) for (const cause of Object.keys(causes))
for (const off of [[], [OFF]]) for (const foreground of [false, true]) for (const byName of [false, true]) {
    if (!kept && (unreadable || cause !== 'none')) continue;
    if (!off.length && !foreground && !unreadable) continue;  // a read forward has a fix step
    const fix = Object.assign({ off, foreground, by_name: byName, http_mode: 'tailscale serve --bg 8321',
        kept, unreadable_store: unreadable }, kept ? causes[cause] : {});
    rows.push({ kept, unreadable, cause, off: off.length, foreground, byName, html: _remoteAccessTcpForwardHTML(fix) });
}
out({ rows });
"""


def test_every_state_claims_only_what_jacked_read(tmp_path):
    rows = _run_js(tmp_path, _CROSS.replace("__CLI__", json.dumps(CLI_FIELDS)), js_file=FORWARD_JS)["rows"]

    assert len(rows) == 62  # 6 fresh renders, 56 kept renders
    for row in rows:
        html, label = row["html"], {key: value for key, value in row.items() if key != "html"}
        assert EM_DASH not in html, label
        assert "holds a raw TCP forward" not in html, label
        assert "saved config" not in html, label
        assert HTTP_MODE in html, label
        if row["cause"] == "no CLI":
            assert "cannot find the tailscale CLI" in html, label
            assert "make sure that" not in html, label
        if NOT_INSTALLED in html:
            assert html.index(HTTP_MODE) < html.index(NOT_INSTALLED), label
        if not row["kept"] and row["byName"]:
            assert "sends raw TCP from your tailnet" not in html, label
        if row["kept"] and row["cause"] in ("tailscale down", "no CLI") and row["unreadable"]:
            assert "jacked could not read its own saved record" in html, label
            assert "so no check can read the config" in html, label


# --- R4-e: the first step of the 403 text fits every state ------------------------------


def test_the_403_copy_and_the_switch_hint_point_to_the_steps_of_the_state():
    """In the state "no CLI found", turning off the forward does not lift the
    lock (N1). So the first step is the card, which shows the steps of the state."""
    from jacked.api.remote_access import RAW_TCP_FORWARD_MESSAGE
    from jacked.api.routes.settings_remote import _TCP_FORWARD_MESSAGE

    accounts = (WEB_JS / "components" / "accounts.js").read_text(encoding="utf-8")
    hint = re.search(r'raw_tcp_forward: "([^"]*)"', accounts).group(1)

    for text in (RAW_TCP_FORWARD_MESSAGE, _TCP_FORWARD_MESSAGE, hint):
        assert "holds a raw TCP forward" not in text
        assert "counts a raw TCP forward of tailscale serve to this dashboard" in text
        assert "Turn off the raw TCP forward" not in text
        assert "Settings > Advanced shows the steps that remove the lock in this state." in text
        assert text.endswith("Then, to keep remote access, use HTTP mode.")
        assert EM_DASH not in text
