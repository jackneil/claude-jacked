"""The remote-access card when tailscaled runs in userspace-networking mode (review V1 of PR-2).

The server sends ``userspace: true`` in ``raw_tcp_forward_fix``. The card
names the mode and the fix (a TUN device), never a serve forward that jacked
did not read, and it keeps the off commands of a serve forward as a further
step. Skipped when node is not on PATH.
"""

from __future__ import annotations

from tests.unit.test_web_js_remote_access_forward import (  # noqa: F401 - the node skip mark
    EM_DASH,
    HTTP_MODE,
    OFF,
    _code,
    _note,
    _text,
    pytestmark,
)

TUN_FIX = (
    f"run tailscaled with a TUN device: remove {_code('--tun=userspace-networking')}, "
    f"or set {_code('TS_USERSPACE=false')} in the Tailscale container"
)


def test_userspace_mode_names_the_mode_and_the_tun_fix(tmp_path):
    html = _note(tmp_path, off=[], userspace=True)

    assert ("tailscaled runs in userspace-networking mode on this machine. It relays each tailnet "
            "connection to this dashboard from 127.0.0.1.") in html
    assert f"To fix this, {TUN_FIX} on this machine." in html
    assert "Tailscale serve sends raw TCP" not in html
    assert HTTP_MODE in html
    assert EM_DASH not in _text(html)


def test_userspace_mode_with_a_serve_forward_gives_both_steps(tmp_path):
    html = _note(tmp_path, userspace=True)

    assert f"To fix this, {TUN_FIX} on this machine. Also run {_code(OFF)}." in html


def test_a_kept_userspace_answer_names_what_the_last_read_found(tmp_path):
    html = _note(tmp_path, off=[], userspace=True, kept=True, kept_reason="the tailscale command did not answer in time")

    assert ("The last check found tailscaled in userspace-networking mode, which relays each tailnet "
            "connection to this dashboard from 127.0.0.1.") in html
    assert "a raw TCP forward of tailscale serve" not in html
