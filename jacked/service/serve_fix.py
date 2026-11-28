"""What the remote-access card says about a raw TCP forward of ``tailscale serve``.

``jacked.service.serve_forward`` holds the answer. This module puts it in
the words and fields of the card and of the 403 bodies. Every name of
``serve_forward`` is read when it is used, so a test that replaces
``serve_forward.PROBE`` reaches it.
"""

from __future__ import annotations

from jacked.service import serve_forward, tailscale_cli
from jacked.service.serve_config import CLI_NOT_FOUND, NO_CLI, NO_DAEMON
from jacked.service.serve_forward import KEPT_AFTER_RESTART, STORE_UNREADABLE

# The words for a kept answer on the remote-access card. No em-dashes.
_CAUSE_TEXT = {
    "TimeoutExpired": "the tailscale command did not answer in time",
    "JSONDecodeError": "the tailscale command gave an answer that jacked cannot read",
    "not a JSON object": "the tailscale command gave an answer that jacked cannot read",
    KEPT_AFTER_RESTART: "the first check after a restart has not ended",
    NO_DAEMON: "Tailscale is not running",
    STORE_UNREADABLE: "the saved state could not be read",
    NO_CLI: "jacked found no tailscale CLI",
    CLI_NOT_FOUND: "jacked found no tailscale CLI, and it cannot prove that Tailscale is not on this machine",
}


def describe_cause(cause: str | None) -> str:
    """The card words for the cause of a kept answer.

    >>> describe_cause("TimeoutExpired"), describe_cause("exit 1")
    ('the tailscale command did not answer in time', 'the tailscale command failed')
    """
    return _CAUSE_TEXT.get(cause or "", "the tailscale command failed")


def raw_tcp_forward_fix() -> dict | None:
    """How to fix a raw TCP forward to this port, or None when none is found.

    ``off`` holds the commands that turn off each background forward.
    ``foreground`` says that a foreground ``tailscale serve`` command has
    one, which ends when that command stops. ``http_mode`` serves the
    dashboard in HTTP mode instead. ``kept`` says that the last check could
    not read the config, so jacked keeps the last answer, and ``kept_reason``
    says why in the card's words. ``daemon_down`` says that the reason is
    "Tailscale is not running". ``by_name`` says that a forward names a host:
    jacked cannot see how Tailscale resolves it, so it counts the forward.
    ``unreadable_store`` says that the kept forward came from a saved state
    that jacked could not read (``serve_store``). ``cli_not_found`` says that
    the reason is "no CLI found, and a sign of Tailscale". Then
    ``cli_signs`` names the signs that jacked found, ``cli_unchecked`` the
    paths that it could not check (ruling R4-b), ``cli_folders`` the folders
    where the jacked service looks for the CLI, and ``cli_fix`` how to make it
    findable. The signs come from the check (``ServeForwardProbe.cli_evidence``),
    so the card names what decided the state and a GET does no scan (R4-h).
    Each field holds constants of the code only (``Sign.card`` and
    ``tailscale_cli.card_cli_folders``): under a raw TCP forward the card can
    go to a relayed tailnet device. The log names the live folders (round 4,
    addition 1).
    """
    port = serve_forward.service_port()
    if serve_forward.PROBE.state(port) != serve_forward.FORWARDED:
        return None
    fix = serve_forward.PROBE.fix_for(port)
    keeping, cause = serve_forward.PROBE.kept()
    cli_not_found = keeping and cause == CLI_NOT_FOUND
    found, unchecked, _ = serve_forward.PROBE.cli_evidence() if cli_not_found else ((), (), ())
    card_folders = tailscale_cli.card_cli_folders() if cli_not_found else []
    return {
        "unreadable_store": serve_forward.PROBE.unreadable_store(),
        "off": list(fix["off"]),
        "foreground": fix["foreground"],
        "http_mode": f"tailscale serve --bg {port}",
        "by_name": fix["by_name"],
        "kept": keeping,
        "kept_reason": describe_cause(cause) if keeping else None,
        "daemon_down": keeping and cause == NO_DAEMON,
        "cli_not_found": cli_not_found,
        # Constants of the code only: the card can go to a relayed tailnet device.
        "cli_signs": [sign.card() for sign in found],
        "cli_unchecked": [sign.card() for sign in unchecked],
        "cli_folders": card_folders,
        "cli_fix": tailscale_cli.cli_fix(card_folders) if cli_not_found else None,
    }
