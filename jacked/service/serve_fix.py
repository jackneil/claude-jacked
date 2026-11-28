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
from jacked.service.tailscale_paths import CHANGEABLE, MISSING, SCRIPT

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


# Why jacked does not run a CLI that it found, for each category of refusal
# (ruling R5-b, PR2-A rule 6). The card (remote-access-forward.js) has the same words.
_REFUSED_WHY = {
    CHANGEABLE: "another user can change it",
    MISSING: "a file that it runs is not there or cannot be read",
    SCRIPT: "it is a launcher script that jacked cannot check",
}


def describe_cause(cause: str | None) -> str:
    """The card words for the cause of a kept answer.

    >>> describe_cause("TimeoutExpired"), describe_cause("exit 1")
    ('the tailscale command did not answer in time', 'the tailscale command failed')
    """
    return _CAUSE_TEXT.get(cause or "", "the tailscale command failed")


def cli_not_found_warning(found: tuple, unchecked: tuple) -> str:
    """The WARNING of a stretch of checks that run no tailscale CLI, in the words of the card.

    It names the files and settings that jacked found apart from the paths
    that it could not check (ruling R4-b), and the category of each CLI that
    the trust check refused, and no other category (rulings R5-b, PR2-A). Every
    value is a constant of the code.
    """
    refused = tailscale_cli.refused_categories(found + unchecked)
    why = ", and ".join(_REFUSED_WHY[category] for category in refused)
    lead = f"jacked does not run the tailscale CLI that it found, because {why}" if refused else "jacked found no tailscale CLI"
    clauses = [f"it found these Tailscale files and settings: {', '.join(map(str, found))}."] if found else []
    clauses += [f"it could not check these paths: {', '.join(map(str, unchecked))}."] if unchecked else []
    return (
        f"{lead}, and {' Also, '.join(clauses)} jacked cannot read the tailscale serve config, so it cannot "
        "see a raw TCP forward. The jacked service looks for the CLI in these folders: "
        f"{', '.join(tailscale_cli.cli_folders())}. To fix this, {tailscale_cli.cli_fix(refused=refused)}."
    )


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
    ``userspace`` says that tailscaled runs in userspace-networking mode, so
    it relays every port of this machine from 127.0.0.1 (review V1): the fix
    is a TUN device. ``unreadable_store`` says that the kept forward came from a saved state
    that jacked could not read (``serve_store``). ``cli_not_found`` says that
    the reason is "no CLI found, and a sign of Tailscale". Then
    ``cli_signs`` names the signs that jacked found, ``cli_unchecked`` the
    paths that it could not check (ruling R4-b), ``cli_folders`` the folders
    where the jacked service looks for the CLI, and ``cli_fix`` how to give
    jacked a CLI that it runs. ``cli_refused`` holds the category of each CLI
    that the trust check refused (``tailscale_paths.CHANGEABLE``, ``MISSING``
    and ``SCRIPT``), so the fix is to reinstall Tailscale (rulings R5-b, PR2-A).
    ``clear_seconds`` is the time between the two checks that clear the lock
    when they find no CLI and no sign (ruling F3). The fields come from one
    snapshot of the probe (``ServeForwardProbe.snapshot``, ruling R5-g), so
    the card names what decided the state and a GET does no scan (R4-h).
    Each field holds constants of the code only (``tailscale_cli.Sign`` and
    ``tailscale_cli.cli_folders``), and the server log names the same, so
    every viewer gets the same fields (ruling R5-i).
    """
    port = serve_forward.service_port()
    snap = serve_forward.PROBE.snapshot(port)  # one check, one lock (ruling R5-g)
    if snap["state"] != serve_forward.FORWARDED:
        return None
    fix, keeping, cause = snap["fix"], snap["keeping"], snap["cause"]
    cli_not_found = keeping and cause == CLI_NOT_FOUND
    found, unchecked = (snap["found"], snap["unchecked"]) if cli_not_found else ((), ())
    refused = tailscale_cli.refused_categories(found + unchecked)
    return {
        "unreadable_store": snap["unreadable_store"],
        "off": list(fix["off"]),
        "foreground": fix["foreground"],
        "http_mode": f"tailscale serve --bg {port}",
        "by_name": fix["by_name"],
        "userspace": bool(fix.get("userspace")),
        "kept": keeping,
        "kept_reason": describe_cause(cause) if keeping else None,
        "daemon_down": keeping and cause == NO_DAEMON,
        "cli_not_found": cli_not_found,
        # Constants of the code only (tailscale_cli.Sign): every viewer gets the same lists (ruling R5-i).
        "cli_signs": [str(sign) for sign in found],
        "cli_unchecked": [str(sign) for sign in unchecked],
        "cli_folders": tailscale_cli.cli_folders() if cli_not_found else [],
        "cli_refused": refused,
        "cli_fix": tailscale_cli.cli_fix(refused=refused) if cli_not_found else None,
        # The same fix as steps with exact lines, where it has lines to copy (review V8).
        "cli_fix_steps": tailscale_cli.cli_fix_steps(refused=refused) if cli_not_found else None,
        # Two checks this far apart with no CLI and no sign clear the lock (ruling F3).
        "clear_seconds": int(serve_forward.WINDOW_SECONDS),
    }
