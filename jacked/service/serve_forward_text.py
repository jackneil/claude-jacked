"""The WARNING text of a raw TCP forward to the service port (``jacked.service.serve_forward``).

Each text names only what the check read: the off commands of the serve
config, a foreground ``tailscale serve`` command, or tailscaled in
userspace-networking mode (``jacked.service.tun_mode``). Every value is a
constant of the code or a port number: under a raw TCP forward, a relayed
tailnet device can read the server log (``GET /api/logs/server``).
"""

from __future__ import annotations

# The fix of userspace-networking mode. The container image of Tailscale
# selects the mode with TS_USERSPACE (cmd/containerboot), and tailscaled with
# --tun (cmd/tailscaled).
USERSPACE_FIX = (
    "run tailscaled with a TUN device: remove `--tun=userspace-networking`, "
    "or set `TS_USERSPACE=false` in the Tailscale container"
)


def fix_text(fix: dict, daemon_down: bool) -> str:
    """The fix of the forwards in ``fix``, one step after another.

    ``daemon_down``: the last check found that tailscaled does not run, so
    an off command fails until it starts.

    >>> fix_text({"off": ("tailscale serve --tcp=8321 off",), "foreground": False}, False)
    'run `tailscale serve --tcp=8321 off`'
    >>> fix_text({"off": (), "foreground": False, "userspace": True}, False).startswith("run tailscaled with a TUN")
    True
    """
    steps = [USERSPACE_FIX] if fix.get("userspace") else []
    if fix["off"]:
        steps.append("run " + " and ".join(f"`{command}`" for command in fix["off"]))
    if fix["foreground"]:
        steps.append("stop the `tailscale serve` command that runs in the foreground")
    # A store that did not read has no commands: `tailscale serve status` shows them.
    text = ", and ".join(steps) or "run `tailscale serve status` and turn off each raw TCP forward to this port"
    return f"start Tailscale, then {text}" if daemon_down else text


def forwarded_warning(port: int, fix: dict, daemon_down: bool) -> str:
    """The WARNING of a check that counts a raw TCP forward to ``port``.

    >>> forwarded_warning(8321, {"off": (), "foreground": False, "userspace": True}, False).split(". ")[0]
    'tailscaled runs in userspace-networking mode on this machine'
    """
    if fix.get("userspace"):
        lead = (
            "tailscaled runs in userspace-networking mode on this machine. It relays each tailnet "
            f"connection to port {port} from 127.0.0.1"
        )
    else:
        lead = f"jacked counts a raw TCP forward of tailscale serve to port {port}"
    return (
        f"{lead}. Tailnet devices then connect through this machine, so jacked refuses every "
        "change that comes in through this machine. "
        f"Fix: {fix_text(fix, daemon_down)}. Then, to keep remote access, use HTTP mode: "
        f"`tailscale serve --bg {port}`."
    )
