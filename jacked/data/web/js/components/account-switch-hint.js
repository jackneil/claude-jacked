/**
 * jacked web dashboard: why this browser may not switch accounts
 * One sentence for each reason that the server gives when it refuses an
 * account switch (credentialActivationReason). accounts.js shows it as the
 * tooltip of the disabled Use Account button and as the hint on the
 * accounts view. Load it right after accounts.js.
 */

// Why this browser may not switch accounts, in the user's words. One sentence
// per server reason, used twice each: as the disabled button's tooltip and as
// the single muted hint on the accounts view. The four denials have different
// fixes (flip a toggle, widen a scope, turn off a raw TCP forward of tailscale
// serve, or open the dashboard on the host with no proxy), so they must not
// share a sentence.
// No em-dashes: this is user-facing copy.
const CREDENTIAL_SWITCH_HINTS = {
    remote_access_off: "Account switching from this browser is off. Turn on remote access under Settings > Advanced on the host machine.",
    outside_scope: "This browser's address is outside the remote access scope. Widen the scope under Settings > Advanced on the host machine.",
    not_direct: "Account switching from this browser is off: this page came through a proxy, or by a name that is not a loopback address, so jacked counts it as remote. On the host, open the dashboard at its localhost address with no proxy between.",
    raw_tcp_forward: "Account switching is off while jacked counts a raw TCP forward to this dashboard (tailscale serve in TCP mode, or tailscaled in userspace-networking mode). Settings > Advanced shows the steps that remove the lock in this state. Then, to keep remote access, use HTTP mode.",
};

// The hints where another app hosts the dashboard. It shows no Settings page and has
// no remote access, so one sentence serves the toggle and the scope, and the lock names
// its fix. remote_access.py (HOSTED_REMOTE_MESSAGE, RAW_TCP_FORWARD_HOSTED_FIX) has the same words.
const HOSTED_REMOTE_HINT = "Make this change in the app on the computer that runs jacked.";
const HOSTED_FORWARD_HINT = "Account switching is off while jacked counts a raw TCP forward to this dashboard (tailscale serve in TCP mode, or tailscaled in userspace-networking mode). To remove the lock, turn off each TCP forward of tailscale serve to the port of this dashboard, and run tailscaled without userspace-networking mode. Tailscale must be running, and jacked must be able to run its tailscale command, so that jacked can see the change.";

// An older server sends no reason with the denial; the toggle is the likelier
// cause and the safer thing to point at, so it is the fallback.
function credentialSwitchHint() {
    const reason = window.jackedState.credentialActivationReason;
    if (reason !== 'not_direct' && typeof isHostedDashboard === 'function' && isHostedDashboard()) {
        return reason === 'raw_tcp_forward' ? HOSTED_FORWARD_HINT : HOSTED_REMOTE_HINT;
    }
    // Own-property lookup only: a reason the server never sends must not
    // resolve through Object.prototype into a title attribute.
    return Object.prototype.hasOwnProperty.call(CREDENTIAL_SWITCH_HINTS, reason)
        ? CREDENTIAL_SWITCH_HINTS[reason]
        : CREDENTIAL_SWITCH_HINTS.remote_access_off;
}
