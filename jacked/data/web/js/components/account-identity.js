/**
 * jacked web dashboard: who an account is (the left side of a card's row 1)
 * The title is the email for every provider. Next to it: the organization as
 * a tag, the label that the user typed, the order number and the token pills.
 * accounts.js draws the card with it, and account-menu.js reads the label.
 * Load it after accounts.js.
 */

/**
 * The label that the user typed for this account, or ''. The server tells it
 * apart from the name that the provider's profile put in display_name
 * (custom_label, jacked/api/account_label.py). An older server sends no
 * custom_label: then the stored name, unless it is the email in any case.
 */
function accountCustomLabel(acct) {
    const name = acct.custom_label === undefined ? acct.display_name : acct.custom_label;
    const label = String(name || '').trim();
    return label.toLowerCase() === String(acct.email || '').trim().toLowerCase() ? '' : label;
}

/**
 * The text of the organization tag, or '' when jacked knows no name. One
 * email can be a personal account and a team seat, so the tag is on every
 * Claude card. Anthropic names a personal organization "<email>'s
 * Organization": that says only "Personal". A name that is only the email
 * again gets no tag: the email is the title.
 */
function accountOrgTag(acct) {
    const name = String(acct.organization_name || '').trim();
    const email = String(acct.email || '').trim().toLowerCase();
    if (!name || name === acct.organization_uuid || name.toLowerCase() === email) return '';
    return name.toLowerCase().replace('\u2019', "'") === email + "'s organization" ? 'Personal' : name;
}

/**
 * True when another card would read the same: the same provider, email,
 * organization tag and label. Such a card shows its account number, which
 * stays the same after a reorder.
 */
function accountLooksLikeAnother(acct, peers) {
    const provider = acct.provider || 'claude';
    const org = accountOrgTag(acct);
    const label = accountCustomLabel(acct);
    return peers.some(other => other.id !== acct.id && (other.provider || 'claude') === provider
        && other.email === acct.email && accountCustomLabel(other) === label
        && (!org || accountOrgTag(other) === org));
}

/** The left side of row 1: provider, status, email, organization, label, order, tokens, flags. */
function renderAccountIdentity(acct, peers) {
    const status = getAccountStatus(acct);
    const email = acct.email || 'Unknown';
    const org = accountOrgTag(acct);
    const label = accountCustomLabel(acct);
    const secondary = [accountLooksLikeAnother(acct, peers) ? `Account #${acct.id}` : '',
        label !== org ? label : ''].filter(Boolean).join(' ');
    const flags = [
        status === 'disabled' ? '<span class="badge badge-muted">Disabled</span>' : '',
        renderUsageBlockBadge(acct),
        acct.has_extra_usage ? '<span class="badge badge-success">Extra Usage</span>' : '',
    ].join('');
    return `
        <div class="account-identity flex flex-wrap items-center gap-x-2 gap-y-1">
            ${providerBadge(acct.provider || 'claude')}
            <span class="status-dot ${status}"></span>
            <span class="account-email font-medium text-white truncate" title="${escapeHtml(email)}">${escapeHtml(email)}</span>
            ${org ? `<span class="account-org truncate" title="Organization: ${escapeHtml(org)}">${escapeHtml(org)}</span>` : ''}
            ${secondary ? `<span class="account-secondary text-xs text-slate-400 truncate" title="${escapeHtml(secondary)}">${escapeHtml(secondary)}</span>` : ''}
            ${getPriorityBadge(acct.priority || 0)}
            ${renderTokenPills(acct)}
            ${flags}
        </div>`;
}
