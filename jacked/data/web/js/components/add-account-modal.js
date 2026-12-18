/**
 * jacked web dashboard: Add Account provider & login-mode modal.
 *
 * Extracted from account-actions.js and loaded right after it in index.html.
 * Lets CLI-backed providers (Codex, Grok, Antigravity) choose explicitly
 * between importing the currently signed-in CLI session or launching an
 * isolated sign-in in a fresh browser profile so additional accounts can be
 * added without logging out of the active CLI session.
 */

const _ADD_CLI_PROVIDERS = new Set(['codex', 'grok', 'antigravity']);

function _countProviderAccounts(provider) {
    const accounts = (window.jackedState && window.jackedState.accounts) || [];
    return accounts.filter((a) => (a && (a.provider || 'claude').toLowerCase()) === provider).length;
}

/**
 * Open the Add Account modal.
 * @returns {Promise<{provider: string, newLogin: boolean}|null>}
 */
async function _confirmAddAccount() {
    let chosenMode = 'import';
    const result = await Swal.fire({
        title: 'Add account',
        html: `
            <div class="text-left space-y-3 text-sm text-slate-300">
                <div class="space-y-1.5">
                    <div><b>Claude</b>: opens browser tabs to authorize (usage + Claude Code tokens).</div>
                    <div><b>Codex</b>: imports your signed-in Codex account or signs into a new account in an isolated profile.</div>
                    <div><b>Grok</b>: imports the current CLI login without opening a browser, or starts a new sign-in.</div>
                    <div><b>Antigravity</b>: imports or opens Google sign-in for Gemini Antigravity (<code>agy</code>).</div>
                </div>
                <div id="add-acct-cli-mode" class="hidden rounded-lg border border-slate-700 bg-slate-900/60 p-3 space-y-2">
                    <div class="text-xs font-semibold uppercase tracking-wide text-slate-400">Account source</div>
                    <label class="flex items-start gap-2 cursor-pointer">
                        <input type="radio" name="jacked-add-mode" value="new_login" class="mt-0.5">
                        <span>
                            <span class="block font-medium text-slate-200">Sign in to a new account</span>
                            <span class="block text-xs text-slate-400">Opens a separate sign-in. Your active CLI login stays untouched.</span>
                        </span>
                    </label>
                    <label class="flex items-start gap-2 cursor-pointer">
                        <input type="radio" name="jacked-add-mode" value="import" class="mt-0.5">
                        <span>
                            <span class="block font-medium text-slate-200">Import current CLI login</span>
                            <span class="block text-xs text-slate-400">Connects the account signed in on the computer running jacked.</span>
                        </span>
                    </label>
                </div>
            </div>
        `,
        input: 'radio',
        inputOptions: { claude: 'Claude', codex: 'Codex', grok: 'Grok', antigravity: 'Antigravity' },
        inputValue: 'claude',
        inputValidator: (value) => (value ? undefined : 'Select a provider.'),
        didOpen: (popup) => {
            const modeWrap = popup.querySelector('#add-acct-cli-mode');
            const providerRadios = popup.querySelectorAll('input[name="swal2-radio"]');
            const modeRadios = popup.querySelectorAll('input[name="jacked-add-mode"]');
            const syncMode = (provider) => {
                if (!modeWrap) return;
                const isCli = _ADD_CLI_PROVIDERS.has(provider);
                modeWrap.classList.toggle('hidden', !isCli);
                if (!isCli) return;
                chosenMode = _countProviderAccounts(provider) > 0 ? 'new_login' : 'import';
                modeRadios.forEach((r) => { r.checked = r.value === chosenMode; });
            };
            modeRadios.forEach((r) => r.addEventListener('change', () => {
                if (r.checked) chosenMode = r.value;
            }));
            providerRadios.forEach((r) => r.addEventListener('change', () => {
                if (r.checked) syncMode(r.value);
            }));
            syncMode('claude');
        },
        showCancelButton: true,
        confirmButtonText: 'Continue',
        cancelButtonText: 'Cancel',
    });
    if (!result.isConfirmed || !result.value) return null;
    const provider = result.value;
    return {
        provider,
        newLogin: _ADD_CLI_PROVIDERS.has(provider) && chosenMode === 'new_login',
    };
}
