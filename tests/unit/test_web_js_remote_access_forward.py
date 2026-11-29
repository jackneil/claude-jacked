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
from html import escape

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
    "cli_refused": [],
    "clear_seconds": 30,
}
REFUSED_FIX = ("reinstall Tailscale from a trusted source, with the package manager of this system, so that root "
               "owns the tailscale CLI and each folder above it. jacked does not run a tailscale CLI that another user can change")
CLEAR = "Then jacked clears the lock when two checks, 30 seconds apart, find no tailscale CLI and no sign of Tailscale."
TERMINAL = ("A jacked that you start from a terminal looks in the folders of the PATH of that terminal in place of the "
            "service PATH, and then in the installer folders. For that jacked, add "
            '<code class="font-mono whitespace-nowrap">/usr/local/bin</code> to the PATH of that terminal, or start jacked as the service.')
TAIL = "jacked keeps the lock until a check can read the serve config. Until then, it refuses"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _code(text):
    return f'<code class="font-mono whitespace-nowrap">{text}</code>'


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
    # R5-h: files and settings (a registry key is not a file).
    assert ("jacked found these Tailscale files and settings on this machine: "
            f"{_code('tailscaled binary /usr/sbin/tailscaled')}, {_code('state folder /var/lib/tailscale')}.") in html
    # R5-c: the lock clears with a read, or with two checks that find no sign (ruling F3).
    assert ("jacked keeps the lock until a check can read the serve config, or until two checks, 30 seconds "
            "apart, find no tailscale CLI and no sign of Tailscale. Until then, it refuses") in html
    assert ("The jacked service looks for the tailscale CLI in these folders: "
            f"{_code('/usr/local/bin')}, {_code('/usr/bin')}, {_code('/bin')}, {_code('/snap/bin')}.") in html
    # R5-h (TERMINAL-PATH-ALSO): a terminal jacked searches its PATH in place of the service PATH.
    assert TERMINAL in html and "also looks" not in html
    assert "put the tailscale CLI in a folder" not in html  # no link to the macOS app binary
    assert ("To fix this, put the tailscale CLI, or a link to it, in /usr/local/bin. "
            "jacked then reads the config at the next check.") in html
    assert f"To turn off the forward, run {_code(OFF)}." in html
    assert f"If Tailscale is not on this machine, remove each Tailscale file and setting that jacked found. {CLEAR}" in html
    # R4-e: HTTP mode follows the fix of the cause, before the branch for no Tailscale.
    assert html.index(HTTP_MODE) < html.index(NOT_INSTALLED)
    # Never the time-out fix: `tailscale serve status --json` works in the owner's shell.
    assert "make sure that" not in html
    assert "did not answer in time" not in html
    assert EM_DASH not in html


def test_a_path_that_jacked_could_not_check_keeps_the_lock_until_a_read(tmp_path):
    """R5-c (F3, CARD-CLEAR-CLAIM): no step to change a permission, and no claim
    that removing a file clears the lock: an unchecked path is still a sign."""
    unchecked = "LocalAPI socket /run/tailscale/tailscaled.sock (PermissionError)"
    for signs in ([], ["state folder /var/lib/tailscale"]):
        fields = dict(CLI_FIELDS, cli_signs=signs, cli_unchecked=[unchecked])
        html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **fields)

        assert f"jacked could not check these paths: {_code(unchecked)}. jacked cannot tell whether they are there." in html
        assert "jacked keeps the lock until a check can read the serve config. Until then" in html
        advice = html.replace("PermissionError", "").lower()  # the error name of a path is no advice
        for word in ("read access", "permission", "clears the lock", "remove each"):
            assert word not in advice, word


_REFUSED_WHY = {
    "changeable": "another user can change that file",
    "missing": "a file that it runs is not there or cannot be read",
    "script": "it is a launcher script that jacked cannot check",
}


def _server_fix(categories):
    """The reinstall fix of the server on Linux for these categories (tailscale_cli.cli_fix)."""
    from types import SimpleNamespace
    from unittest import mock

    from jacked.service import tailscale_cli

    with mock.patch.object(tailscale_cli, "sys", SimpleNamespace(platform="linux")):
        return tailscale_cli.cli_fix(refused=categories)


@pytest.mark.parametrize(
    "categories", [["changeable"], ["missing"], ["script"], ["changeable", "script"], ["changeable", "missing", "script"]]
)
def test_a_refused_cli_names_each_category_that_jacked_read_and_never_a_launcher(tmp_path, categories):
    """R5-b and PR2-A rule 6: the card says why jacked does not run the CLI, in the
    words of each category that the server read, and no other one."""
    fix = _server_fix(categories)
    if categories == ["changeable"]:
        assert fix == REFUSED_FIX
    fields = dict(CLI_FIELDS, cli_refused=categories, cli_fix=fix,
                  cli_signs=["tailscale CLI that another user can change /home/linuxbrew/.linuxbrew/bin/tailscale"])
    html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **fields)

    why = ", and ".join(_REFUSED_WHY[category] for category in categories)
    assert (f"Now jacked does not run the tailscale CLI that it found, because {why}. "
            "So jacked cannot read the config again.") in html
    assert f"To fix this, {escape(fix)}. jacked then reads the config at the next check." in html
    lead = html[: html.index("To fix this")]
    for category, words in _REFUSED_WHY.items():
        assert (words in lead) == (category in categories), (category, lead)
    for word in ("shell script", "a link to it", "Add Now", "to the PATH of that terminal", "cannot find the tailscale CLI"):
        assert word not in html, word


def test_an_empty_list_of_refusals_is_a_missing_cli(tmp_path):
    """cli_refused is a list: an empty one (truthy in JS) names no refusal."""
    html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **CLI_FIELDS)

    assert "Now jacked cannot find the tailscale CLI" in html
    assert "does not run the tailscale CLI" not in html


def test_no_cli_found_with_an_unreadable_store_names_both_causes(tmp_path):
    """L-4 (a), ruling R4-e: the unreadable record first, then the missing CLI."""
    html = _note(tmp_path, off=[], kept=True, kept_reason=CLI_REASON, unreadable_store=True, **CLI_FIELDS)

    assert ("jacked could not read its own saved record of a raw TCP forward of tailscale serve to this dashboard, "
            "so it counts a forward. jacked also cannot find the tailscale CLI, so no check can read the config.") in html
    assert "The last check that read the Tailscale config found" not in html
    assert "jacked found these Tailscale files and settings on this machine:" in html
    assert "To fix this, put the tailscale CLI, or a link to it, in /usr/local/bin." in html
    assert "To turn off the forward" not in html
    assert EM_DASH not in html


def test_the_terminal_step_shows_only_with_usr_local_bin(tmp_path):
    """Windows has no /usr/local/bin: there the installer folders that a terminal jacked searches suffice."""
    fields = dict(CLI_FIELDS, cli_fix="reinstall Tailscale, so that its CLI is in Program Files",
                  cli_folders=[r"C:\Windows\System32", r"C:\Windows", r"C:\Program Files\Tailscale"])
    html = _note(tmp_path, kept=True, kept_reason=CLI_REASON, **fields)

    assert "in place of the service PATH, and then in the installer folders." in html
    assert "to the PATH of that terminal" not in html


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


def test_a_kept_forward_to_a_host_name_does_not_say_where_the_traffic_goes(tmp_path):
    """R5-h (KEPT-BYNAME-LEAD): the kept lead says what R4-d says for a fresh read."""
    for fields in ({"kept_reason": "the tailscale command failed"}, {"daemon_down": True, "kept_reason": "x"}, CLI_FIELDS):
        html = _note(tmp_path, by_name=True, kept=True, **fields)

        assert "forward of tailscale serve to this dashboard" not in html
        assert ("found a raw TCP forward to a host name on the dashboard port. jacked does not look up that "
                "name, so it counts the forward as one to this dashboard.") in html
        assert html.count("host name") == 1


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

    assert title == "jacked cannot tell tailnet devices from this machine, so this setting is locked. The note below shows the cause and the fix."


# --- Every state at once (L-4 test) ---------------------------------------------------

_CROSS = r"""
const OFF = 'tailscale serve --tcp=8321 off';
const causes = {
    none: {},
    'time-out': { kept_reason: 'the tailscale command did not answer in time' },
    'tailscale down': { kept_reason: 'Tailscale is not running', daemon_down: true },
    'no CLI': Object.assign({ kept_reason: 'no CLI' }, __CLI__),
    'no CLI, a path not checked': Object.assign({ kept_reason: 'no CLI' }, __CLI__,
        { cli_unchecked: ['LocalAPI socket /run/tailscale/tailscaled.sock (PermissionError)'] }),
    'a refused CLI': Object.assign({ kept_reason: 'no CLI' }, __CLI__, { cli_refused: ['changeable'], cli_fix: __REFUSED__ }),
    'a refused CLI, not read': Object.assign({ kept_reason: 'no CLI' }, __CLI__, { cli_refused: ['missing'], cli_fix: __MISSING__ }),
    'a refused script': Object.assign({ kept_reason: 'no CLI' }, __CLI__, { cli_refused: ['script'], cli_fix: __SCRIPT__ }),
    'no CLI, macOS': Object.assign({ kept_reason: 'no CLI' }, __CLI__, __MAC__),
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


def _mac_fix(monkeypatch):
    """The real macOS fix fields of the server (tailscale_cli on darwin): the text and its steps."""
    from types import SimpleNamespace

    from jacked.service import tailscale_cli

    monkeypatch.setattr(tailscale_cli, "sys", SimpleNamespace(platform="darwin"))
    return {"cli_fix": tailscale_cli.cli_fix(), "cli_fix_steps": tailscale_cli.cli_fix_steps()}


def _sentences(paragraph_html):
    """The sentence count of one paragraph: its text, with no code block."""
    text = _text(re.sub(r"<pre\b.*?</pre>", "", paragraph_html, flags=re.S))
    return len(re.findall(r"[.?!](?=\s|$)", text.strip()))


def test_every_state_claims_only_what_jacked_read(tmp_path, monkeypatch):
    script = (_CROSS.replace("__CLI__", json.dumps(CLI_FIELDS)).replace("__REFUSED__", json.dumps(REFUSED_FIX))
              .replace("__MISSING__", json.dumps(_server_fix(["missing"])))
              .replace("__SCRIPT__", json.dumps(_server_fix(["script"])))
              .replace("__MAC__", json.dumps(_mac_fix(monkeypatch))))
    rows = _run_js(tmp_path, script, js_file=FORWARD_JS)["rows"]

    assert len(rows) == 132  # 6 fresh renders, 126 kept renders (9 causes)
    for row in rows:
        html, label = row["html"], {key: value for key, value in row.items() if key != "html"}
        assert EM_DASH not in html, label
        assert "holds a raw TCP forward" not in html, label
        assert "saved config" not in html, label
        assert HTTP_MODE in html, label
        assert "read access" not in html and "permission" not in html.replace("PermissionError", "").lower(), label  # R5-c
        assert "also looks" not in html, label  # R5-h
        if row["byName"] and not row["unreadable"]:
            # R5-h, R4-d. A record that did not read holds no target, so it has no host name.
            assert "forward of tailscale serve to this dashboard" not in html, label
        if row["cause"].startswith("no CLI"):
            assert "cannot find the tailscale CLI" in html, label
            assert "make sure that" not in html, label
        if row["cause"] == "no CLI, a path not checked":
            assert "clears the lock" not in html, label  # R5-c: an unchecked path is still a sign
        # Review V8 and the STE rule for UI copy: 6 sentences or fewer in each paragraph.
        paragraphs = re.findall(r"<p>(.*?)</p>", html, flags=re.S)
        assert paragraphs and len(re.findall(r"<p[\s>]", html)) == len(paragraphs), label
        assert max(_sentences(text) for text in paragraphs) <= 6, (label, [_sentences(text) for text in paragraphs])
        if row["cause"] == "no CLI, macOS":
            # Reading 6: the app goes in /Applications first, then "Add Now" and the exec line.
            first, add_now = html.index("Put the Tailscale app in /Applications."), html.index("Add Now")
            assert first < add_now < html.index("exec &quot;/Applications/Tailscale.app"), label
            # Review V8: each exact line on its own line of a code block, with no sentence period.
            assert ("<code>#!/bin/sh\nexec &quot;/Applications/Tailscale.app/Contents/MacOS/Tailscale&quot; "
                    "&quot;$@&quot;</code></pre>") in html, label
            assert "<code>chmod +x /usr/local/bin/tailscale</code></pre>" in html, label
        if row["cause"].startswith("a refused"):
            assert "does not run the tailscale CLI that it found" in html, label
            assert "shell script" not in html and "a link to it" not in html and "in place of" not in html, label
            # PR2-A rule 6: only the category that jacked read.
            assert ("another user can change" in html) == (row["cause"] == "a refused CLI"), label
            assert ("not there or cannot be read" in html) == (row["cause"] == "a refused CLI, not read"), label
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

    hints = (WEB_JS / "components" / "account-switch-hint.js").read_text(encoding="utf-8")
    hint = re.search(r'raw_tcp_forward: "([^"]*)"', hints).group(1)

    for text in (RAW_TCP_FORWARD_MESSAGE, _TCP_FORWARD_MESSAGE, hint):
        assert "holds a raw TCP forward" not in text
        # Both relays that the lock counts (review V1 of PR-2).
        assert "counts a raw TCP forward to this dashboard (tailscale serve in TCP mode, or tailscaled in userspace-networking mode)" in text
        assert "Turn off the raw TCP forward" not in text
        assert "Settings > Advanced shows the steps that remove the lock in this state." in text
        assert text.endswith("Then, to keep remote access, use HTTP mode.")
        assert EM_DASH not in text
