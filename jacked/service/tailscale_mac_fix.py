"""The macOS fix of "no tailscale CLI found": steps for the card and one text for the log.

Ruling R5-a: the CLI integration of the app, in the labels of the app
(:data:`jacked.service.tailscale_paths.MAC_CLI_LABELS`), or a shell script as
its two exact lines plus ``chmod +x``. A link to the app binary does not work
(tailscale/tailscale#11510).

This fix shows only when no trusted app is in /Applications or
~/Applications: ``tailscale_cli.tailscale_program`` runs a trusted one
directly, and a refused one gets a reinstall fix (R5-b). So the first step
puts the app in /Applications, and the CLI integration and the script (whose
exec line names /Applications) come after that step (reading 6 of round 5).

The card shows each exact line apart from the text (review V8 of PR-2): a
line that a user copies with a sentence period does not run.
"""

from __future__ import annotations

from jacked.service.tailscale_paths import MAC_CLI_LABELS

SCRIPT_PATH = "/usr/local/bin/tailscale"
SCRIPT_LINES = ("#!/bin/sh", 'exec "/Applications/Tailscale.app/Contents/MacOS/Tailscale" "$@"')
CHMOD = f"chmod +x {SCRIPT_PATH}"


def mac_fix_steps() -> list[dict]:
    """The steps of the fix, in order. ``lines`` holds the exact lines of a step.

    Each ``text`` has 6 sentences or fewer, so the card shows each step as one
    short paragraph.

    >>> steps = mac_fix_steps()
    >>> steps[0]["text"].split(". ")[0]
    'Put the Tailscale app in /Applications'
    >>> [step["lines"] for step in steps if "lines" in step][1]
    ['chmod +x /usr/local/bin/tailscale']
    """
    labels = MAC_CLI_LABELS
    return [
        {"text": (
            "Put the Tailscale app in /Applications. Install it again if it is there already. "
            "jacked then runs the app binary at the next check."
        )},
        {"text": (
            "Use the CLI integration of the Standalone variant of the Tailscale app if jacked still finds no tailscale CLI. "
            f'Select "{labels["macMenuSettingsWindowedTitle"]}" in the Tailscale menu. '
            f'Find the row "{labels["mac_tailscaleCLITitle"]}". '
            f'Use the control in that row to open the sheet "{labels["addToPathHeader"]}".'
        )},
        {"text": (
            f'Select "{labels["cliAddNow"]}". Type an administrator password if macOS asks for one. '
            "The app then adds /usr/local/bin/tailscale."
        )},
        {"text": (
            f'Put a shell script named tailscale in /usr/local/bin if Settings has no "{labels["mac_tailscaleCLITitle"]}" row. '
            "Write these two lines in the script:"
        ), "lines": list(SCRIPT_LINES)},
        {"text": "Make the file executable with this command:", "lines": [CHMOD]},
        {"text": "Do not use a link to the app binary, because it does not work."},
    ]


def mac_fix_text() -> str:
    """The same steps as one text for the log, with each exact line in backticks.

    The text starts in lower case and has no final period: the caller writes
    "To fix this, {text}."

    >>> text = mac_fix_text()
    >>> text.startswith("put the Tailscale app in /Applications. ")
    True
    >>> "Make the file executable with this command: `chmod +x /usr/local/bin/tailscale`." in text
    True
    """
    parts = []
    for step in mac_fix_steps():
        text = step["text"]
        if step.get("lines"):
            text = f"{text} " + " and ".join(f"`{line}`" for line in step["lines"]) + "."
        parts.append(text)
    joined = " ".join(parts).rstrip(".")
    return joined[0].lower() + joined[1:]
