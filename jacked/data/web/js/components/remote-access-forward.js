// The Settings > Advanced card text for a raw TCP forward of tailscale serve.
// remote-access.js (loaded after this file) shows it in place of the
// local-only note. The server sends the state (/api/settings/remote-access,
// raw_tcp_forward_fix). No em-dashes: the text is user-facing.

// The toggle tooltip while a raw TCP forward of tailscale serve goes to this
// port, for a browser that came in through this machine.
const REMOTE_ACCESS_TCP_FORWARD_TITLE = 'Turn off the raw TCP forward of tailscale serve to change this setting.';

// The first sentences of the forward note, true for each state of the answer:
// a fresh read, Tailscale not running, a store that did not read, or a kept
// answer after a check that could not read the config. No em-dashes.
function _remoteAccessTcpForwardLead(fix) {
    const refused = 'every change that comes in through this machine, also from the browser on this machine.';
    if (!fix.kept) {
        return `Tailscale serve sends raw TCP from your tailnet to this dashboard. jacked cannot tell those devices from this machine. So it refuses ${refused}`;
    }
    let lead;
    if (fix.daemon_down) {
        lead = 'The saved Tailscale serve config holds a raw TCP forward to this dashboard. Tailscale is not running now, and the forward comes back when it starts.';
    } else if (fix.unreadable_store) {
        lead = 'jacked could not read its saved tailscale serve state, so it counts a raw TCP forward to this dashboard until a check reads the config.';
    } else {
        const reason = fix.kept_reason ? ` (${escapeHtml(fix.kept_reason)})` : '';
        lead = `The last check found a raw TCP forward of tailscale serve to this dashboard. jacked could not read the tailscale serve config again${reason}, so it keeps that answer.`;
    }
    return `${lead} Until a check reads the config, jacked refuses ${refused}`;
}

// Shown in place of the local-only note while a raw TCP forward of tailscale
// serve goes to this port and this browser came in through this machine. The
// commands come from the server. One instruction for each sentence, and HTTP
// mode is a second step: it does not lift the lock. No em-dashes: user-facing.
function _remoteAccessTcpForwardHTML(fix) {
    fix = fix || {};
    const code = (text) => `<code class="font-mono break-all">${escapeHtml(text)}</code>`;
    const off = (Array.isArray(fix.off) ? fix.off : []).map(code);
    const steps = [];
    if (off.length) steps.push(`run ${off.join(' and ')}`);
    if (fix.foreground) steps.push(`stop the ${code('tailscale serve')} command that runs in the foreground`);
    const then = steps.map((step, index) => ` ${index ? 'Also' : 'Then'} ${step}.`).join('');
    let fixText;
    if (fix.kept && fix.daemon_down) {
        fixText = ` To fix this, start Tailscale on this machine.${then} jacked clears the lock at the next check.`;
    } else if (fix.kept) {
        fixText = ` To fix this, make sure that ${code('tailscale serve status --json')} works on this machine.${then}`;
    } else {
        fixText = steps.length ? ` To fix this, ${steps[0]} on this machine.${steps.length > 1 ? ` Also ${steps[1]}.` : ''}` : '';
    }
    const byName = fix.by_name
        ? ' The forward uses a host name. jacked cannot see how Tailscale resolves that name, so it counts the forward as one to this machine.'
        : '';
    const httpMode = fix.http_mode
        ? ` Then, to keep remote access, use HTTP mode: ${code(fix.http_mode)}.`
        : '';
    return `<p class="text-xs text-yellow-300 mt-2 text-pretty">${_remoteAccessTcpForwardLead(fix)}${byName}${fixText}${httpMode}</p>`;
}
