// The Settings > Advanced card text for a raw TCP forward of tailscale serve.
// remote-access.js (loaded after this file) shows it in place of the
// local-only note. The server sends the state (/api/settings/remote-access,
// raw_tcp_forward_fix). No em-dashes: the text is user-facing.

// The toggle tooltip while a raw TCP forward of tailscale serve goes to this
// port, for a browser that came in through this machine. It is true in each
// state: the note below names the fix for the state.
const REMOTE_ACCESS_TCP_FORWARD_TITLE = 'jacked counts a raw TCP forward of tailscale serve, so this setting is locked. The note below shows the fix.';

// The first sentences of the forward note. Each lead claims only what jacked
// read (ruling R3-c): a fresh read, a read before Tailscale stopped or before
// the CLI went missing, its own saved record that did not read, or a kept
// answer after a check that could not read the config. No em-dashes.
function _remoteAccessTcpForwardLead(fix) {
    const refused = 'every change that comes in through this machine, also from the browser on this machine.';
    if (!fix.kept) {
        return `Tailscale serve sends raw TCP from your tailnet to this dashboard. jacked cannot tell those devices from this machine. So it refuses ${refused}`;
    }
    const lastRead = 'The last check that read the Tailscale config found a raw TCP forward of tailscale serve to this dashboard.';
    let lead;
    if (fix.unreadable_store) {
        lead = 'jacked could not read its own saved record of a raw TCP forward of tailscale serve to this dashboard, so it counts a forward.';
    } else if (fix.daemon_down) {
        lead = `${lastRead} Tailscale is not running now, so jacked cannot read the config again. Tailscale keeps the forward in its saved config.`;
    } else if (fix.cli_not_found) {
        lead = `${lastRead} Now jacked cannot find the tailscale CLI, so it cannot read the config again.`;
    } else {
        const reason = fix.kept_reason ? ` (${escapeHtml(fix.kept_reason)})` : '';
        lead = `The last check found a raw TCP forward of tailscale serve to this dashboard. jacked could not read the tailscale serve config again${reason}, so it keeps that answer.`;
    }
    const signs = Array.isArray(fix.cli_signs) ? fix.cli_signs : [];
    if (fix.cli_not_found && signs.length) {
        lead += ` jacked found these signs of Tailscale on this machine: ${signs.map(_remoteAccessCode).join(', ')}.`;
    }
    return `${lead} Until a check reads the config, jacked refuses ${refused}`;
}

function _remoteAccessCode(text) {
    return `<code class="font-mono break-all">${escapeHtml(text)}</code>`;
}

// The fix of the state "no CLI found, but Tailscale is on this machine"
// (ruling R3-b). The folders and the fix text come from the server, which
// takes them from the CLI locator. ``turnOff`` holds the off steps.
function _remoteAccessCliFixText(fix, turnOff) {
    const folders = (Array.isArray(fix.cli_folders) ? fix.cli_folders : []).map(_remoteAccessCode).join(', ');
    let text = folders ? ` The jacked service looks for the tailscale CLI in these folders: ${folders}.` : '';
    if (fix.cli_fix) text += ` To fix this, ${escapeHtml(fix.cli_fix)}. jacked then reads the config at the next check.`;
    if (turnOff.length) text += ` To turn off the forward, ${turnOff.join(', and ')}.`;
    return `${text} If Tailscale is not on this machine, remove each sign. Then jacked clears the lock at the second check.`;
}

// Shown in place of the local-only note while a raw TCP forward of tailscale
// serve goes to this port and this browser came in through this machine. The
// commands come from the server. One instruction for each sentence, and HTTP
// mode is a second step: it does not lift the lock. No em-dashes: user-facing.
function _remoteAccessTcpForwardHTML(fix) {
    fix = fix || {};
    const code = _remoteAccessCode;
    const off = (Array.isArray(fix.off) ? fix.off : []).map(code);
    const steps = [];
    if (off.length) steps.push(`run ${off.join(' and ')}`);
    if (fix.foreground) steps.push(`stop the ${code('tailscale serve')} command that runs in the foreground`);
    const then = steps.map((step, index) => ` ${index ? 'Also' : 'Then'} ${step}.`).join('');
    let fixText;
    if (fix.kept && fix.cli_not_found) {
        fixText = _remoteAccessCliFixText(fix, steps);
    } else if (fix.kept && fix.daemon_down) {
        // Without an off command, jacked cannot say that the next check clears the lock.
        const after = off.length ? ' jacked clears the lock at the next check.' : ' jacked then reads the config at the next check.';
        fixText = ` To fix this, start Tailscale on this machine.${then}${after}`;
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
