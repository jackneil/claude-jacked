"""The fixed paths and words about Tailscale that jacked knows.

Every value here is a constant of the code, so the card and the log can show
it to any viewer (round 4 addition 1 of Task 7b). ``tailscale_cli`` finds and
runs the CLI with these values, and it names the signs of Tailscale with them.
"""

from __future__ import annotations

TAILSCALE_CLI = "tailscale"

# Linux packages that put the CLI outside the service PATH: snap, NixOS, a
# multi-user Nix profile and Linuxbrew.
_LINUX_CLI_PATHS = (
    "/snap/bin/tailscale",
    "/run/current-system/sw/bin/tailscale",
    "/nix/var/nix/profiles/default/bin/tailscale",
    "/home/linuxbrew/.linuxbrew/bin/tailscale",
)

# Where tailscaled puts its LocalAPI socket: tailscale's paths/paths.go,
# function DefaultTailscaledSocket.
# Trade-off of the QNAP path: it is in /tmp, so another local user can make a
# fake socket there. That fake can only keep the lock on (fail closed): remote
# access through this machine stays blocked, and the card shows the recovery.
# Without the path, a QNAP host where tailscaled runs and jacked finds no CLI
# would clear the lock while the forward is there (fail open).
_DAEMON_SOCKETS = {
    "darwin": ("/var/run/tailscaled.socket",),
    "unix": (
        "/var/run/tailscale/tailscaled.sock",
        "/run/tailscale/tailscaled.sock",
        "/var/packages/Tailscale/var/tailscaled.sock",
        "/var/packages/Tailscale/etc/tailscaled.sock",
        "/tmp/tailscale/tailscaled.sock",
        "/perm/tailscaled/tailscaled.sock",
    ),
}

# Signs that stay while tailscaled is stopped (F-1 and ruling R3-a of Task 7b
# fix round 3). A stopped tailscaled removes its socket, so with the socket
# alone "stopped" reads as "not installed". Each entry is (kind, path).
# Sources: tailscale release/dist/unixpkgs/pkgs.go (the deb and the rpm:
# /usr/sbin/tailscaled, /lib/systemd/system/tailscaled.service);
# cmd/tailscaled/install_darwin.go (/usr/local/bin/tailscaled and
# /Library/LaunchDaemons/com.tailscale.tailscaled.plist);
# cmd/tailscaled/tailscaled.openrc (/usr/sbin/tailscaled); paths/paths_unix.go,
# statePath (/var/lib/tailscale, /var/db/tailscale on FreeBSD and OpenBSD,
# /Library/Tailscale, /perm/tailscaled on gokrazy); cmd/tailscaled/tailscaled.go
# (/var/packages/Tailscale on Synology). Packages: FreeBSD ports
# security/tailscale (/usr/local/bin/tailscaled, /usr/local/etc/rc.d/tailscaled),
# OpenBSD ports net/tailscale (/etc/rc.d/tailscaled), the Arch file list
# (/usr/bin/tailscaled, /usr/lib/systemd/system/tailscaled.service), the Alpine
# tailscale-openrc file list (/etc/init.d/tailscale), nixpkgs
# nixos/modules/services/networking/tailscale.nix (environment.systemPackages
# and systemd.packages: /run/current-system/sw/bin, /etc/systemd/system), the
# Homebrew formula tailscale.rb (bin/tailscaled, also on Linux, so
# /home/linuxbrew/.linuxbrew/bin; `require_root`) and Homebrew service.rb (the
# label homebrew.mxcl.<formula>, in /Library/LaunchDaemons for a root service).
# By convention, not from a package file: /snap/tailscale (snapd mounts each
# snap at /snap/<name>), and /usr/local/sbin/tailscaled and
# /usr/local/bin/tailscaled on Linux (a manual install; from review finding
# F-1). A sign that an uninstall leaves keeps the lock: the card names it, so
# the owner can remove it.
_STAYING_SIGNS = {
    "darwin": (
        ("tailscaled binary", "/usr/local/bin/tailscaled"),
        ("tailscaled binary", "/opt/homebrew/bin/tailscaled"),
        ("state folder", "/Library/Tailscale"),
        ("service file", "/Library/LaunchDaemons/com.tailscale.tailscaled.plist"),
        ("service file", "/Library/LaunchDaemons/homebrew.mxcl.tailscale.plist"),
    ),
    "unix": (
        ("tailscaled binary", "/usr/sbin/tailscaled"),
        ("tailscaled binary", "/usr/bin/tailscaled"),
        ("tailscaled binary", "/usr/local/sbin/tailscaled"),
        ("tailscaled binary", "/usr/local/bin/tailscaled"),
        ("tailscaled binary", "/run/current-system/sw/bin/tailscaled"),
        ("tailscaled binary", "/home/linuxbrew/.linuxbrew/bin/tailscaled"),
        ("snap", "/snap/tailscale"),
        ("state folder", "/var/lib/tailscale"),
        ("state folder", "/var/db/tailscale"),
        ("state folder", "/var/packages/Tailscale"),
        ("state folder", "/perm/tailscaled"),
        ("service file", "/lib/systemd/system/tailscaled.service"),
        ("service file", "/usr/lib/systemd/system/tailscaled.service"),
        ("service file", "/etc/systemd/system/tailscaled.service"),
        ("service file", "/etc/init.d/tailscale"),
        ("service file", "/usr/local/etc/rc.d/tailscaled"),
        ("service file", "/etc/rc.d/tailscaled"),
    ),
}
_SERVICE_KEY = r"SYSTEM\CurrentControlSet\Services\Tailscale"
# The app binary as the card names it (with no app folder).
_MAC_APP_BINARY = "Tailscale.app/Contents/MacOS/Tailscale"
_WINDOWS_CLI = r"C:\Program Files\Tailscale\tailscale.exe"
# What the card and the log show after the constant end of a path that comes
# from the home folder or the environment (round 4 addition 1, ruling R5-h).
IN_HOME = "in your home folder"
IN_PROGRAM_FILES = "in the folder that ProgramFiles names"
IN_XDG_DATA_HOME = "in the folder that XDG_DATA_HOME names"
IN_PATH = "in a folder of the PATH of jacked"
IN_FIND_BIN_ENV = "in the folder that UV_TOOL_BIN_DIR, XDG_BIN_HOME or LOCALAPPDATA names"
# The categories of the reason why the trust check refuses a CLI (ruling R5-b,
# PR2-A rule 6), and the sign kind of each. The card and the log name only the
# category that jacked read.
CHANGEABLE = "changeable"  # another user can change a file or folder on the way
MISSING = "missing"  # a file on the way is not there, or jacked could not read it
SCRIPT = "script"  # a launcher script that jacked cannot check
REFUSED_KINDS = {
    CHANGEABLE: "tailscale CLI that another user can change",
    MISSING: "tailscale CLI whose file is not there or cannot be read",
    SCRIPT: "tailscale launcher script that jacked cannot check",
}
# The labels of the CLI integration of the Standalone variant of the macOS
# app, as /Applications/Tailscale.app/Contents/Resources/Base.lproj/
# Localizable.strings gives them (Tailscale 1.104.5, read 2026-11-28; ruling
# R5-a). The table has no "Install Now". The strings, verbatim:
#   "macMenuSettingsWindowedTitle" = "Settings…";
#   "mac_tailscaleCLITitle" = "CLI integration:";
#   "addToPathHeader" = "Add “tailscale” Command to PATH";
#   "cliAddNow" = "Add Now";
#   "cliCommandAdded" = "/usr/local/bin/tailscale added";
MAC_CLI_LABELS = {
    "macMenuSettingsWindowedTitle": "Settings…",
    "mac_tailscaleCLITitle": "CLI integration:",
    "addToPathHeader": "Add “tailscale” Command to PATH",
    "cliAddNow": "Add Now",
}
