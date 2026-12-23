/**
 * jacked web dashboard: the account menu (the three-dot menu of a card)
 * Its rows (renderAccountMenu), and how it opens, closes, keeps the focus and
 * picks its side (initAccountMenuHandlers). Each row keeps its button class
 * and its data-* attributes, so the action handlers in account-actions.js bind
 * to it. Load it after accounts.js.
 */

// The space between the button and the menu (px): mt-1 below, .opens-up above.
const ACCOUNT_MENU_GAP = 4;

/**
 * The account menu keeps the provider's full org name or a short org ID.
 */
function accountOrgLabel(acct) {
    if (acct.organization_name) return acct.organization_name;
    if (acct.organization_uuid) return acct.organization_uuid.slice(0, 8) + '…';
    return '';
}

// Icon paths for the overflow-menu rows (same stroke style as the rest of the
// card: fill="none", stroke="currentColor", viewBox 0 0 24 24).
const ACCOUNT_MENU_ICONS = {
    copy: 'M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z',
    rename: 'M15.232 5.232l3.536 3.536m-2.036-5.036a2.5 2.5 0 113.536 3.536L6.5 21.036H3v-3.572L16.732 3.732z',
    reauth: 'M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15',
    key: 'M15 7a2 2 0 012 2m4 0a6 6 0 01-7.743 5.743L11 17H9v2H7v2H4a1 1 0 01-1-1v-2.586a1 1 0 01.293-.707l5.964-5.964A6 6 0 1121 9z',
    disable: 'M18.364 18.364A9 9 0 005.636 5.636m12.728 12.728A9 9 0 015.636 5.636m12.728 12.728L5.636 5.636',
    enable: 'M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z',
    usage: 'M14 5h5v5m0-5l-8 8m-1-7H6a1 1 0 00-1 1v11a1 1 0 001 1h11a1 1 0 001-1v-4',
    delete: 'M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16',
};

/**
 * Render one overflow-menu row.
 *
 * `cls` MUST stay the legacy button class (btn-copy-cmd, btn-edit-label,
 * btn-reauth, btn-authorize-cc, btn-toggle, btn-delete) and `attrs` MUST
 * carry the same data-* attributes the old inline buttons carried — the
 * handlers in account-actions.js bind by those classes and read those
 * attributes.
 */
function renderAccountMenuItem(cls, attrs, iconKey, text, colorCls) {
    const color = colorCls || 'text-slate-300 hover:bg-slate-700/60';
    return `<button class="${cls} account-menu-item w-full flex items-center gap-2.5 px-3 py-2 text-xs text-left ${color} transition-colors" role="menuitem" ${attrs}>
                <svg class="w-3.5 h-3.5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="${ACCOUNT_MENU_ICONS[iconKey]}"/></svg>
                <span>${text}</span>
            </button>`;
}

/**
 * The link to the provider's own usage page, or '' when the provider catalog
 * has no address for it (providerUsageUrl, util/provider.js). A real link: a
 * middle click, a copy of the address and a screen reader all work.
 */
function renderUsagePageLink(provider) {
    const url = typeof providerUsageUrl === 'function' ? providerUsageUrl(provider) : '';
    if (!url) return '';
    return `<a class="account-menu-item w-full flex items-center gap-2.5 px-3 py-2 text-xs text-left text-slate-300 hover:bg-slate-700/60 transition-colors" role="menuitem" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" title="Opens in a new tab">
                <svg class="w-3.5 h-3.5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="${ACCOUNT_MENU_ICONS.usage}"/></svg>
                <span>Usage page</span>
            </a>`;
}

/**
 * Render the kebab (three-dot) overflow menu for an account card.
 *
 * Everything the user does rarely lives here instead of on the card face:
 * the provider's usage page, copy launch command, rename, re-auth, authorize
 * the Claude Code token, enable/disable, delete — plus the account id and the
 * full organization name, which are worth seeing occasionally but not worth
 * permanent card space.
 *
 * Re-auth is ALWAYS present for Claude accounts, never gated on
 * validation_status: accounts revalidate at most hourly, so the DB can still
 * say 'valid' after a token died, and gating the only re-auth affordance on
 * jacked's own state hid it exactly when that state was wrong. The kebab
 * carries a small attention dot when jacked does know re-auth is needed, so
 * the now-hidden action stays discoverable at a glance.
 */
function renderAccountMenu(acct) {
    const status = getAccountStatus(acct);
    // The window keeper's needs_reauth verdict lights the same dot: every
    // token it holds was rejected, and Re-auth in this menu is the fix.
    const keeperNeedsReauth = !!(acct.keeper_state && acct.keeper_state.last_status === 'needs_reauth');
    const needsAttention = status === 'invalid' || status === 'expired' || keeperNeedsReauth;
    const provider = acct.provider || 'claude';
    const label = accountCustomLabel(acct);
    const orgLabel = accountOrgLabel(acct);

    // Metadata header — non-interactive. The account id is here because the
    // REST fallback (`jacked claude <id>`, PATCH /api/auth/accounts/<id>)
    // needs it and nothing else on the card shows it.
    const orgLine = orgLabel
        ? `<div class="text-[11px] text-slate-500 truncate" title="${escapeHtml(orgLabel)}">${escapeHtml(orgLabel)}</div>`
        : '';
    const header = `<div class="px-3 py-2 border-b border-slate-700" role="presentation">
                <div class="text-xs text-slate-500">Account #${escapeHtml(String(acct.id))}</div>
                ${orgLine}
            </div>`;

    // Grok has no jacked launcher, so it gets no launch command to copy.
    const launchCmd = provider === 'codex' ? `jacked codex launch ${acct.id}`
        : ((provider === 'grok' || provider === 'antigravity') ? '' : `jacked claude ${acct.id}`);
    let items = renderUsagePageLink(provider);
    items += launchCmd ? renderAccountMenuItem(
        'btn-copy-cmd',
        `data-id="${acct.id}" data-cmd="${launchCmd}"`,
        'copy',
        'Copy launch command',
    ) : '';

    items += renderAccountMenuItem(
        'btn-edit-label',
        `data-id="${acct.id}" data-label="${escapeHtml(label)}"`,
        'rename',
        label ? 'Rename' : 'Add label',
    );

    const cliReauthTitles = { codex: 'Sign in to this Codex account again, in its browser profile.', grok: 'Sign in to this Grok account again.', antigravity: 'Sign in to this Antigravity Google account again.' };
    if (cliReauthTitles[provider]) {
        items += renderAccountMenuItem(`btn-reauth-${provider}`, `data-id="${acct.id}" data-email="${escapeHtml(acct.email || '')}" title="${cliReauthTitles[provider]}"`, 'reauth', 'Re-auth');
    }
    if (provider === 'claude') {
        const emailAttr = `data-id="${acct.id}" data-email="${escapeHtml(acct.email || '')}"`;
        items += renderAccountMenuItem(
            'btn-reauth',
            `${emailAttr} title="Sign in to this account again. jacked then gets a new usage token and a new Claude Code token."`,
            'reauth',
            'Re-auth',
        );
        // The Claude Code token alone, always offered: the CC Token pill is
        // clickable only while it looks unhealthy, and a switch refused with
        // CC_REAUTH_REQUIRED names this row while the pill looks healthy.
        items += renderAccountMenuItem(
            'btn-authorize-cc',
            `${emailAttr} title="Authorize only the Claude Code token. The account sign-in stays the same."`,
            'key',
            'Authorize Claude Code Token',
        );
    }

    items += renderAccountMenuItem(
        'btn-toggle',
        `data-id="${acct.id}" data-active="${acct.is_active}"`,
        acct.is_active ? 'disable' : 'enable',
        acct.is_active ? 'Disable' : 'Enable',
    );

    items += '<div class="border-t border-slate-700 my-1" role="separator"></div>';

    items += renderAccountMenuItem(
        'btn-delete',
        `data-id="${acct.id}"`,
        'delete',
        'Delete account',
        'text-red-400 hover:text-red-300 hover:bg-red-900/30',
    );

    const dot = needsAttention
        ? '<span class="account-menu-dot" aria-hidden="true"></span>'
        : '';

    // z-30 clears the sibling cards in .accounts-grid (they carry no z-index).
    // A disabled card also gets opacity-60, which opens its own stacking
    // context — .provider-card.menu-open in style.css lifts the whole card
    // while its menu is open so the panel still paints over the next card.
    // The panel opens down; placeAccountMenu() adds .opens-up near the bottom.
    return `
        <div class="account-menu-wrap relative">
            <button class="btn-account-menu relative p-1.5 rounded text-slate-400 hover:text-slate-200 hover:bg-slate-700 transition-colors" data-id="${acct.id}" aria-haspopup="menu" aria-expanded="false" aria-label="Account actions" title="More actions">
                <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 6a1 1 0 110-2 1 1 0 010 2zm0 7a1 1 0 110-2 1 1 0 010 2zm0 7a1 1 0 110-2 1 1 0 010 2z"/></svg>
                ${dot}
            </button>
            <div class="account-menu hidden absolute right-0 top-full mt-1 min-w-[13rem] py-1 bg-slate-800 border border-slate-700 rounded-md shadow-lg z-30" role="menu" aria-label="Account actions" data-menu-for="${acct.id}">
                ${header}
                ${items}
            </div>
        </div>
    `;
}

// ---------------------------------------------------------------------------
// Open, close, focus and side
// ---------------------------------------------------------------------------

// The single open menu, or null. Kept as a reference (not a DOM query) so the
// stale-node case after a re-render is impossible to act on: every render
// clears it in initAccountMenuHandlers().
let _openAccountMenu = null;   // { btn, menu, card }
// Document-level listeners survive re-renders, so they are bound exactly once.
let _accountMenuGlobalsBound = false;

function closeAccountMenu(opts) {
    if (!_openAccountMenu) return;
    const { btn, menu, card } = _openAccountMenu;
    _openAccountMenu = null;
    if (menu) menu.classList.add('hidden');
    if (btn) {
        btn.setAttribute('aria-expanded', 'false');
        if (opts && opts.focusButton && typeof btn.focus === 'function') btn.focus();
    }
    if (card) card.classList.remove('menu-open');
}

/**
 * Which way the menu opens: 'down', or 'up' when it fits in the viewport
 * above its button and not below. When it fits on neither side it takes the
 * side with more room, and up only when the page above the button holds all
 * of it: nothing can scroll above the top of the page.
 * @param {{top: number, bottom: number}} trigger - The button's bounding rect.
 * @param {number} menuHeight - The height of the open menu (px).
 * @param {number} viewportHeight - The height of the viewport (px).
 * @param {number} scrollY - How far the page is scrolled down (px).
 * @returns {'up'|'down'}
 */
function accountMenuPlacement(trigger, menuHeight, viewportHeight, scrollY) {
    const need = menuHeight + ACCOUNT_MENU_GAP;
    const below = viewportHeight - trigger.bottom;
    if (need <= below) return 'down';
    if (need <= trigger.top) return 'up';
    return trigger.top > below && need <= trigger.top + scrollY ? 'up' : 'down';
}

/** Put the open menu on the side that has room. The menu must be visible: a hidden one has no height. */
function placeAccountMenu() {
    if (!_openAccountMenu) return;
    const { btn, menu } = _openAccountMenu;
    if (typeof btn.getBoundingClientRect !== 'function') return;
    const side = accountMenuPlacement(btn.getBoundingClientRect(), menu.offsetHeight, window.innerHeight, window.scrollY || 0);
    menu.classList.toggle('opens-up', side === 'up');
}

function openAccountMenu(btn) {
    const wrap = btn.closest('.account-menu-wrap');
    const menu = wrap ? wrap.querySelector('.account-menu') : null;
    if (!menu) return;
    closeAccountMenu();          // only one menu open at a time
    menu.classList.remove('hidden');
    btn.setAttribute('aria-expanded', 'true');
    const card = btn.closest('[data-account-id]');
    if (card) card.classList.add('menu-open');
    _openAccountMenu = { btn, menu, card };
    placeAccountMenu();
}

function toggleAccountMenu(btn) {
    if (_openAccountMenu && _openAccountMenu.btn === btn) {
        closeAccountMenu();
        return;
    }
    openAccountMenu(btn);
}

// The account id whose menu is open, or null. Callers that rebuild
// #accounts-list (rerenderAccountsView) save this before the swap.
function openAccountMenuId() {
    if (!_openAccountMenu || !_openAccountMenu.btn) return null;
    const id = _openAccountMenu.btn.dataset ? _openAccountMenu.btn.dataset.id : null;
    return id === undefined ? null : id;
}

// Re-open the menu for `id` against the CURRENT DOM. This is the restore half of
// the save/restore pair rerenderAccountsView uses for every other piece of
// transient UI state (expanded details, repo groups, the lookup input, the live
// OAuth banner) — without it a routine websocket re-render closes a menu the
// user is still reading. Returns true when a menu was opened.
//
// The account can legitimately be gone (deleted, filtered out, disabled between
// renders): that is a no-op, never a throw.
function openAccountMenuForId(id) {
    const btn = _accountMenuButton(id);
    if (!btn) return false;
    openAccountMenu(btn);
    return !!_openAccountMenu;
}

/**
 * The menu button of an account on the CURRENT page, or null. Buttons are
 * matched by dataset rather than an interpolated attribute selector so an
 * exotic id can't build a malformed selector.
 */
function _accountMenuButton(id) {
    if (id === null || id === undefined || id === '') return null;
    const scope = document.getElementById('accounts-list') || document;
    if (!scope || typeof scope.querySelectorAll !== 'function') return null;
    const buttons = Array.prototype.slice.call(scope.querySelectorAll('.btn-account-menu'));
    return buttons.find(b => b && b.dataset && String(b.dataset.id) === String(id)) || null;
}

/** Put the focus on the menu button of an account. False when it has no card on the page. */
function focusAccountMenuButton(id) {
    const btn = _accountMenuButton(id);
    if (btn) btn.focus({ preventScroll: true });
    return !!btn;
}

/**
 * The account whose menu or delete question holds the focus, and the order of
 * the cards, or null. A rebuild of the cards (accounts-gate.js) takes the
 * focused element away, and the focus would fall to the top of the page.
 */
function savedAccountMenuFocus() {
    const active = document.activeElement;
    if (!active || typeof active.closest !== 'function') return null;
    const held = active.closest('.account-menu-wrap, .delete-confirm-container');
    const card = held && held.closest('[data-account-id]');
    if (!card) return null;
    const order = [...document.querySelectorAll('.btn-account-menu')].map((b) => String(b.dataset.id));
    return { id: String(card.dataset.accountId), order };
}

/**
 * Put the saved focus back after a rebuild: on the menu button of the same
 * account. When that account is gone (deleted), on the next card, else on the
 * one before it, else on Add Account.
 */
function restoreAccountMenuFocus(saved) {
    if (!saved) return;
    const at = saved.order.indexOf(saved.id);
    const nearest = [saved.id, ...saved.order.slice(at + 1), ...saved.order.slice(0, Math.max(at, 0)).reverse()];
    if (nearest.some((id) => focusAccountMenuButton(id))) return;
    const add = document.getElementById('btn-add-account');
    if (add) add.focus({ preventScroll: true });
}

function _accountMenuItems() {
    if (!_openAccountMenu || !_openAccountMenu.menu) return [];
    return Array.prototype.slice.call(
        _openAccountMenu.menu.querySelectorAll('[role="menuitem"]')
    );
}

// delta = +1 (ArrowDown) / -1 (ArrowUp), wrapping at both ends. Focus starting
// on the kebab button (index -1) enters the list at the matching edge.
function _moveAccountMenuFocus(delta) {
    const items = _accountMenuItems();
    if (items.length === 0) return;
    const current = items.indexOf(document.activeElement);
    const next = current < 0
        ? (delta > 0 ? 0 : items.length - 1)
        : (current + delta + items.length) % items.length;
    if (items[next] && typeof items[next].focus === 'function') items[next].focus();
}

function initAccountMenuHandlers() {
    // Every render replaces #accounts-list wholesale, so a menu that was open
    // belongs to a detached node — drop the reference so no menu can be stuck
    // open (and no stale card keeps the raised z-index) across a poll.
    // Re-opening the menu on the FRESH nodes is the caller's job: see the
    // openAccountMenuId()/openAccountMenuForId() pair in rerenderAccountsView.
    _openAccountMenu = null;

    const list = document.getElementById('accounts-list');
    if (list) {
        // CAPTURE phase on purpose: the item handlers keep their own listeners
        // (.btn-edit-label even calls stopPropagation()), so closing on the
        // bubble would strand the menu open. Capture runs first and only
        // toggles a class, leaving every existing handler untouched — the
        // delete flow still renders its inline confirm into
        // .delete-confirm-container, which sits outside the menu.
        list.addEventListener('click', (e) => {
            const target = e.target;
            if (!target || typeof target.closest !== 'function') return;
            const kebab = target.closest('.btn-account-menu');
            if (kebab) {
                toggleAccountMenu(kebab);
                return;
            }
            // Focus goes back to the button: the row that had it is hidden now.
            if (target.closest('.account-menu')) closeAccountMenu({ focusButton: true });
        }, true);

        list.addEventListener('keydown', (e) => {
            if (!_openAccountMenu) return;
            const target = e.target;
            if (!target || typeof target.closest !== 'function') return;
            if (!target.closest('.account-menu') && !target.closest('.btn-account-menu')) return;
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                _moveAccountMenuFocus(1);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                _moveAccountMenuFocus(-1);
            } else if (e.key === ' ' && target.closest('a.account-menu-item')) {
                // A menu row runs on Space; the browser runs a link only on Enter.
                e.preventDefault();
                target.closest('a.account-menu-item').click();
            }
            // Enter/Space fall through to native <button> activation.
        });
    }

    // Delegation lives on #accounts-list (new element per render); these are
    // on document and window and must never be stacked up render after render.
    if (_accountMenuGlobalsBound) return;
    _accountMenuGlobalsBound = true;

    // CAPTURE phase, for the same reason the list listener above uses it: an
    // outside element whose OWN handler calls stopPropagation() would otherwise
    // never let this run, stranding the menu open with its card still carrying
    // .menu-open (z-index 40) painting over the card beneath it. The per-card
    // .btn-refresh-single handler does exactly that, so opening card A's menu
    // and then clicking card B's refresh icon used to leave A stuck open.
    //
    // Capture is safe because of the two guards below. On the click that OPENS a
    // menu, _openAccountMenu is still null, so this returns before the list-level
    // capture handler opens it. On a click of ANOTHER card's kebab, the guard
    // compares against the currently tracked button — a different button falls
    // through to closeAccountMenu(), and the list handler then opens the new one,
    // which is the desired result.
    document.addEventListener('click', (e) => {
        if (!_openAccountMenu) return;
        const target = e.target;
        if (target && typeof target.closest === 'function') {
            // Clicks on the open menu's own button or panel are handled by the
            // list listener above; anything else counts as "outside".
            if (target.closest('.btn-account-menu') === _openAccountMenu.btn) return;
            if (target.closest('.account-menu') === _openAccountMenu.menu) return;
        }
        closeAccountMenu();
    }, true);

    // A smaller window can take away the room that the menu opened into.
    window.addEventListener('resize', placeAccountMenu);

    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape' || !_openAccountMenu) return;
        closeAccountMenu({ focusButton: true });
    });
}
