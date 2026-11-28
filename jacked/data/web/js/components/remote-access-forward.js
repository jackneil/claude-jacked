// The Settings > Advanced card text for a raw TCP forward of tailscale serve.
// remote-access.js (loaded after this file) shows it in place of the
// local-only note. The server sends the state (/api/settings/remote-access,
// raw_tcp_forward_fix). No em-dashes: the text is user-facing.

// The toggle tooltip while a raw TCP forward of tailscale serve goes to this
// port, for a browser that came in through this machine. It is true in each
// state: the note below names the fix for the state.
const REMOTE_ACCESS_TCP_FORWARD_TITLE = 'jacked counts a raw TCP forward of tailscale serve, so this setting is locked. The note below shows the fix.';

// The first sentences of the forward note. Each lead claims only what jacked
// read (rulings R3-c, R4-c and R4-d): a fresh read, a read before Tailscale
// stopped or before the CLI went missing, its own saved record that did not
// read, or a kept answer after a check that could not read the config. With
// an unreadable record and a second cause, the lead names both (R4-e).
function _remoteAccessTcpForwardLead(fix) {
    const refused = 'every change that comes in through this machine, also from the browser on this machine.';
    if (!fix.kept && fix.by_name) {
        // jacked does not look up the name (ruling V2), so it cannot say where the traffic goes.
        return `The tailscale serve config has a raw TCP forward to a host name on the dashboard port. jacked does not look up that name, so it counts the forward as one to this dashboard. Because of this, jacked refuses ${refused}`;
    }
    if (!fix.kept) {
        return `Tailscale serve sends raw TCP from your tailnet to this dashboard. jacked cannot tell those devices from this machine. So it refuses ${refused}`;
    }
    const lastRead = 'The last check that read the Tailscale config found a raw TCP forward of tailscale serve to this dashboard.';
    let lead;
    if (fix.unreadable_store) {
        lead = 'jacked could not read its own saved record of a raw TCP forward of tailscale serve to this dashboard, so it counts a forward.';
        if (fix.daemon_down) lead += ' Tailscale is not running now, so no check can read the config.';
        else if (fix.cli_not_found) lead += ' jacked also cannot find the tailscale CLI, so no check can read the config.';
    } else if (fix.daemon_down) {
        lead = `${lastRead} Tailscale is not running now, so jacked cannot read the config again.`;
    } else if (fix.cli_not_found) {
        lead = `${lastRead} Now jacked cannot find the tailscale CLI, so it cannot read the config again.`;
    } else {
        const reason = fix.kept_reason ? ` (${escapeHtml(fix.kept_reason)})` : '';
        lead = `The last check found a raw TCP forward of tailscale serve to this dashboard. jacked could not read the tailscale serve config again${reason}, so it keeps that answer.`;
    }
    if (fix.cli_not_found) lead += _remoteAccessCliEvidence(fix);
    return `${lead} jacked keeps the lock until a check can read the serve config. Until then, it refuses ${refused}`;
}

function _remoteAccessCode(text) {
    return `<code class="font-mono break-all">${escapeHtml(text)}</code>`;
}

function _remoteAccessList(items) {
    return (Array.isArray(items) ? items : []).map(_remoteAccessCode).join(', ');
}

// The files that jacked found, apart from the paths that it could not check
// (ruling R4-b). A file is a sign of Tailscale, not proof that it is installed.
function _remoteAccessCliEvidence(fix) {
    const found = _remoteAccessList(fix.cli_signs);
    const unchecked = _remoteAccessList(fix.cli_unchecked);
    return (found ? ` jacked found these Tailscale files on this machine: ${found}.` : '')
        + (unchecked ? ` jacked could not check these paths: ${unchecked}.` : '');
}

// The fix of the state "no CLI found" (ruling R3-b). The folders and the fix
// text come from the server, which takes them from the check that decided
// the state. ``main`` comes before the HTTP-mode step, and ``tail`` (the
// branch for no Tailscale on this machine) comes after it (ruling R4-e).
function _remoteAccessCliFixText(fix, steps) {
    const folders = _remoteAccessList(fix.cli_folders);
    // Constant folders of the jacked service: the card can go to a relayed tailnet
    // device, so the live folders of this process are only in the log (round 4, addition 1).
    let main = folders
        ? ` The jacked service looks for the tailscale CLI in these folders: ${folders}. When you start jacked from a terminal, it can look in other folders. The jacked log names them.`
        : '';
    if (fix.cli_fix) main += ` To fix this, ${escapeHtml(fix.cli_fix)}. jacked then reads the config at the next check.`;
    if (steps.length) main += ` To turn off the forward, ${steps.join(', and ')}.`;
    let tail = '';
    if (Array.isArray(fix.cli_signs) && fix.cli_signs.length) {
        tail += ` If Tailscale is not on this machine, remove each Tailscale file that jacked found. Then jacked clears the lock at the second check.`;
    }
    if (Array.isArray(fix.cli_unchecked) && fix.cli_unchecked.length) {
        tail += ' To let jacked check a path, give the user that runs jacked read access to the folder of that path.';
    }
    return { main, tail };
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
    if (fix.foreground) {
        // A kept answer was read before: the foreground command may have ended since.
        steps.push(fix.kept
            ? `stop each ${code('tailscale serve')} command that still runs in the foreground`
            : `stop the ${code('tailscale serve')} command that runs in the foreground`);
    }
    const then = steps.map((step, index) => ` ${index ? 'Also' : 'Then'} ${step}.`).join('');
    let fixText;
    let tail = '';
    if (fix.kept && fix.cli_not_found) {
        ({ main: fixText, tail } = _remoteAccessCliFixText(fix, steps));
    } else if (fix.kept && fix.daemon_down) {
        // Without an off command, jacked cannot say that the next check clears the lock.
        const after = off.length ? ' jacked clears the lock at the next check.' : ' jacked then reads the config at the next check.';
        fixText = ` To fix this, start Tailscale on this machine.${then}${after}`;
    } else if (fix.kept) {
        fixText = ` To fix this, make sure that ${code('tailscale serve status --json')} works on this machine.${then}`;
    } else {
        fixText = steps.length ? ` To fix this, ${steps[0]} on this machine.${steps.length > 1 ? ` Also ${steps[1]}.` : ''}` : '';
    }
    // A fresh read of a host-name target says so in its lead.
    const byName = fix.by_name && fix.kept
        ? ' The forward uses a host name. jacked cannot see how Tailscale resolves that name, so it counts the forward as one to this machine.'
        : '';
    const httpMode = fix.http_mode
        ? ` Then, to keep remote access, use HTTP mode: ${code(fix.http_mode)}.`
        : '';
    return `<p class="text-xs text-yellow-300 mt-2 text-pretty">${_remoteAccessTcpForwardLead(fix)}${byName}${fixText}${httpMode}${tail}</p>`;
}
