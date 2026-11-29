// The Settings > Advanced card text for a raw TCP forward of tailscale serve.
// remote-access.js (loaded after this file) shows it in place of the
// local-only note. The server sends the state (/api/settings/remote-access,
// raw_tcp_forward_fix). No em-dashes: the text is user-facing.

// The toggle tooltip while a raw TCP forward of tailscale serve goes to this
// port, or tailscaled runs in userspace-networking mode, for a browser that
// came in through this machine. It is true in each state: the note below
// names the cause and the fix for the state.
const REMOTE_ACCESS_TCP_FORWARD_TITLE = 'jacked cannot tell tailnet devices from this machine, so this setting is locked. The note below shows the cause and the fix.';

// Why jacked does not run a CLI that it found, for each category of the
// refusal (rulings R5-b and PR2-A rule 6). The card names only the categories
// that the server sends in cli_refused. serve_fix._REFUSED_WHY has the same words.
const REMOTE_ACCESS_REFUSED_WHY = {
    changeable: 'another user can change that file',
    missing: 'a file that it runs is not there or cannot be read',
    script: 'it is a launcher script that jacked cannot check',
};

function _remoteAccessRefusedWhy(fix) {
    return (Array.isArray(fix.cli_refused) ? fix.cli_refused : [])
        .map((category) => REMOTE_ACCESS_REFUSED_WHY[category])
        .filter(Boolean);
}

// The first sentences of the forward note. Each lead claims only what jacked
// read (rulings R3-c, R4-c, R4-d and R5-h): a fresh read, a read before
// Tailscale stopped or before the CLI went missing, its own saved record that
// did not read, or a kept answer after a check that could not read the config.
// A forward to a host name never says that the target is this dashboard:
// jacked does not look up the name (ruling V2). With an unreadable record and
// a second cause, the lead names both (R4-e).
function _remoteAccessTcpForwardLead(fix) {
    const refused = 'every change that comes in through this machine, also from the browser on this machine.';
    const byName = 'a raw TCP forward to a host name on the dashboard port. jacked does not look up that name, so it counts the forward as one to this dashboard.';
    // Userspace-networking mode relays every port from 127.0.0.1 (review V1).
    const userspace = 'tailscaled in userspace-networking mode, which relays each tailnet connection to this dashboard from 127.0.0.1.';
    if (!fix.kept && fix.userspace) {
        return `tailscaled runs in userspace-networking mode on this machine. It relays each tailnet connection to this dashboard from 127.0.0.1. jacked cannot tell those devices from this machine. So it refuses ${refused}`;
    }
    if (!fix.kept && fix.by_name) {
        return `The tailscale serve config has ${byName} Because of this, jacked refuses ${refused}`;
    }
    if (!fix.kept) {
        return `Tailscale serve sends raw TCP from your tailnet to this dashboard. jacked cannot tell those devices from this machine. So it refuses ${refused}`;
    }
    const found = fix.userspace ? userspace : (fix.by_name ? byName : 'a raw TCP forward of tailscale serve to this dashboard.');
    const lastRead = `The last check that read the Tailscale config found ${found}`;
    // A CLI that the trust check refused (ruling R5-b) is not a missing CLI.
    const why = _remoteAccessRefusedWhy(fix);
    const refusedCli = why.length > 0;
    const noCli = refusedCli
        ? `jacked does not run the tailscale CLI that it found, because ${why.join(', and ')}.`
        : 'jacked cannot find the tailscale CLI.';
    let lead;
    if (fix.unreadable_store) {
        lead = 'jacked could not read its own saved record of a raw TCP forward of tailscale serve to this dashboard, so it counts a forward.';
        if (fix.daemon_down) lead += ' Tailscale is not running now, so no check can read the config.';
        else if (fix.cli_not_found && refusedCli) lead += ` Also, ${noCli} So no check can read the config.`;
        else if (fix.cli_not_found) lead += ' jacked also cannot find the tailscale CLI, so no check can read the config.';
    } else if (fix.daemon_down) {
        lead = `${lastRead} Tailscale is not running now, so jacked cannot read the config again.`;
    } else if (fix.cli_not_found && refusedCli) {
        lead = `${lastRead} Now ${noCli} So jacked cannot read the config again.`;
    } else if (fix.cli_not_found) {
        lead = `${lastRead} Now jacked cannot find the tailscale CLI, so it cannot read the config again.`;
    } else {
        const reason = fix.kept_reason ? ` (${escapeHtml(fix.kept_reason)})` : '';
        lead = `The last check found ${found.replace(/\.$/, '')}. jacked could not read the tailscale serve config again${reason}, so it keeps that answer.`;
    }
    return `${lead} jacked keeps the lock until a check can read the serve config${_remoteAccessCanClear(fix) ? `, or until ${_remoteAccessClearChecks(fix)}` : ''}. Until then, it refuses ${refused}`;
}

function _remoteAccessCode(text) {
    return `<code class="font-mono whitespace-nowrap">${escapeHtml(text)}</code>`;
}

function _remoteAccessList(items) {
    return (Array.isArray(items) ? items : []).map(_remoteAccessCode).join(', ');
}

function _remoteAccessHas(items) {
    return Array.isArray(items) && items.length > 0;
}

// Ruling F3: with no CLI, two checks this far apart that find no CLI and no
// sign clear the lock. A path that jacked could not check is a sign, so with
// one, only a check that reads the config clears the lock (ruling R5-c).
function _remoteAccessCanClear(fix) {
    return Boolean(fix.cli_not_found) && !_remoteAccessHas(fix.cli_unchecked);
}

function _remoteAccessClearChecks(fix) {
    const seconds = Number(fix.clear_seconds) || 30;
    return `two checks, ${seconds} seconds apart, find no tailscale CLI and no sign of Tailscale`;
}

// The files and settings that jacked found, apart from the paths that it
// could not check (rulings R4-b and R5-h). A file is a sign of Tailscale, not
// proof that it is installed, and a registry key is a setting, not a file.
function _remoteAccessCliEvidence(fix) {
    const found = _remoteAccessList(fix.cli_signs);
    const unchecked = _remoteAccessList(fix.cli_unchecked);
    return (found ? ` jacked found these Tailscale files and settings on this machine: ${found}.` : '')
        + (unchecked ? ` jacked could not check these paths: ${unchecked}. jacked cannot tell whether they are there.` : '');
}

// The fix of the state "no CLI found" (ruling R3-b), in its paragraphs: where
// the service looks, the fix, and the forward off step. The folders and the fix
// come from the server. The off step comes before the HTTP-mode step, and
// ``tail`` (the branch for no Tailscale on this machine) comes after it
// (ruling R4-e). No step changes a permission: a Tailscale folder can hold
// the node keys (ruling R5-c).
function _remoteAccessCliFixParts(fix, steps) {
    const folders = _remoteAccessList(fix.cli_folders);
    // Constant folders of the jacked service (round 4, addition 1). A jacked from
    // a terminal searches its own PATH in place of the service PATH (ruling R5-h).
    let where = folders ? `The jacked service looks for the tailscale CLI in these folders: ${folders}.` : '';
    if (folders && !_remoteAccessRefusedWhy(fix).length) {
        where += ' A jacked that you start from a terminal looks in the folders of the PATH of that terminal in place of the service PATH, and then in the installer folders.';
        // The fix puts the CLI in /usr/local/bin. "Put the CLI in a folder of that
        // PATH" would invite a link to the macOS app binary, which does not work.
        if ((fix.cli_folders || []).includes('/usr/local/bin')) {
            where += ` For that jacked, add ${_remoteAccessCode('/usr/local/bin')} to the PATH of that terminal, or start jacked as the service.`;
        }
    }
    let fixHtml = '';
    if (_remoteAccessHas(fix.cli_fix_steps)) {
        fixHtml = _remoteAccessParagraph('To fix this, follow these steps. jacked then reads the config at the next check.')
            + fix.cli_fix_steps.map(_remoteAccessStepHTML).join('');
    } else if (fix.cli_fix) {
        fixHtml = _remoteAccessParagraph(`To fix this, ${escapeHtml(fix.cli_fix)}. jacked then reads the config at the next check.`);
    }
    const off = steps.length ? `To turn off the forward, ${steps.join(', and ')}.` : '';
    // Only when removing what jacked found removes every sign (ruling R5-c).
    const tail = _remoteAccessCanClear(fix) && _remoteAccessHas(fix.cli_signs)
        ? ` If Tailscale is not on this machine, remove each Tailscale file and setting that jacked found. Then jacked clears the lock when ${_remoteAccessClearChecks(fix)}.`
        : '';
    return { where, fixHtml, off, tail };
}

// One paragraph of the note, or nothing for an empty text. The note keeps each
// paragraph to 6 sentences or fewer (review V8).
function _remoteAccessParagraph(html) {
    const text = (html || '').trim();
    return text ? `<p>${text}</p>` : '';
}

// One step of a fix from the server. Its exact lines go one to a line in a
// code block, apart from the text: a line copied with a sentence period does
// not run (review V8).
function _remoteAccessStepHTML(step) {
    const lines = Array.isArray(step && step.lines) ? step.lines : [];
    const block = lines.length
        ? `<pre class="font-mono whitespace-pre-wrap break-words text-yellow-200 bg-slate-900/50 rounded px-3 py-2"><code>${lines.map(escapeHtml).join('\n')}</code></pre>`
        : '';
    return _remoteAccessParagraph(escapeHtml((step && step.text) || '')) + block;
}

// Shown in place of the local-only note while a raw TCP forward of tailscale
// serve goes to this port and this browser came in through this machine. The
// commands come from the server. One instruction for each sentence, and HTTP
// mode is a second step: it does not lift the lock. Short paragraphs: the
// state, what jacked found, the fix, then the forward off step and HTTP mode
// (review V8). No em-dashes: user-facing.
function _remoteAccessTcpForwardHTML(fix) {
    fix = fix || {};
    const code = _remoteAccessCode;
    const p = _remoteAccessParagraph;
    const off = (Array.isArray(fix.off) ? fix.off : []).map(code);
    const steps = [];
    if (fix.userspace) {
        steps.push(`run tailscaled with a TUN device: remove ${code('--tun=userspace-networking')}, or set ${code('TS_USERSPACE=false')} in the Tailscale container`);
    }
    if (off.length) steps.push(`run ${off.join(' and ')}`);
    if (fix.foreground) {
        // A kept answer was read before: the foreground command may have ended since.
        steps.push(fix.kept
            ? `stop each ${code('tailscale serve')} command that still runs in the foreground`
            : `stop the ${code('tailscale serve')} command that runs in the foreground`);
    }
    const then = steps.map((step, index) => ` ${index ? 'Also' : 'Then'} ${step}.`).join('');
    const httpMode = fix.http_mode
        ? ` Then, to keep remote access, use HTTP mode: ${code(fix.http_mode)}.`
        : '';
    const lead = p(_remoteAccessTcpForwardLead(fix));
    if (fix.kept && fix.cli_not_found) {
        const parts = _remoteAccessCliFixParts(fix, steps);
        const body = lead + p(_remoteAccessCliEvidence(fix)) + p(parts.where) + parts.fixHtml + p(`${parts.off}${httpMode}${parts.tail}`);
        return `<div class="text-xs text-yellow-300 mt-2 text-pretty space-y-1">${body}</div>`;
    }
    let fixText;
    if (fix.kept && fix.daemon_down) {
        // Without an off command, jacked cannot say that the next check clears the lock.
        const after = off.length ? ' jacked clears the lock at the next check.' : ' jacked then reads the config at the next check.';
        fixText = ` To fix this, start Tailscale on this machine.${then}${after}`;
    } else if (fix.kept) {
        fixText = ` To fix this, make sure that ${code('tailscale serve status --json')} works on this machine.${then}`;
    } else {
        fixText = steps.length ? ` To fix this on this machine, ${steps[0]}.${steps.slice(1).map((step) => ` Also ${step}.`).join('')}` : '';
    }
    return `<div class="text-xs text-yellow-300 mt-2 text-pretty space-y-1">${lead}${p(`${fixText}${httpMode}`)}</div>`;
}
