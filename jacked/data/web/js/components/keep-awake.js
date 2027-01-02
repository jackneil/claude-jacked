/**
 * jacked web dashboard: the Keep Awake control in the sidebar footer
 * One button that says whether the jacked service keeps the host computer
 * awake, and the menu that changes it (/api/keep-awake). index.html holds the
 * button and the empty menu; this script fills the menu. Load it after
 * websocket.js and app.js.
 */

const KEEP_AWAKE_PATH = '/api/keep-awake';
const KEEP_AWAKE_FAILED = 'Keep Awake did not change. Try again.';

// [choice, label] in menu order. A number is a count of minutes.
const KEEP_AWAKE_CHOICES = [
    [60, 'For 1 hour'],
    [120, 'For 2 hours'],
    [240, 'For 4 hours'],
    [480, 'For 8 hours'],
    ['forever', 'Until I turn it off'],
];

const KEEP_AWAKE_OFF_TONE = ['text-slate-400', 'hover:text-white', 'hover:bg-slate-700'];
const KEEP_AWAKE_ON_TONE = ['text-teal-400', 'bg-teal-600/20', 'hover:text-teal-300', 'hover:bg-teal-600/30'];

const _keepAwake = {
    state: null,       // the last answer of the server
    busy: false,       // a change is in flight
    asked: 0,          // the number of the last request sent
    applied: 0,        // the number of the newest answer shown
    endTimer: null,    // runs when the hold ends
    shownError: null,  // the last error that a toast showed
    items: [],         // the menu items, in order; the last one is Turn off
};

// ---------------------------------------------------------------------------
// The label and the request
// ---------------------------------------------------------------------------

/** The text of the button for a state of the API. */
function keepAwakeLabel(state) {
    if (!state.active) return 'Keep Awake';
    if (!state.until) return 'Awake until turned off';
    const end = new Date(state.until);
    const time = end.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    // An end on another day names the day, as the tray and the CLI do.
    const today = end.toDateString() === new Date(Date.now()).toDateString();
    return 'Awake until ' + time + (today ? '' : ' ' + end.toLocaleDateString([], { weekday: 'short' }));
}

/** What a menu choice asks of the API: the method of the api client and the body. */
function keepAwakeRequest(choice) {
    if (choice === 'off') return { method: 'delete' };
    return { method: 'post', body: choice === 'forever' ? {} : { minutes: choice } };
}

// ---------------------------------------------------------------------------
// The state
// ---------------------------------------------------------------------------

/**
 * Send one request and show the state that it returns. An answer that is
 * older than the one on the page is dropped: a change sends its own push
 * event, so a read and a change can cross.
 */
async function _askKeepAwake(method, body) {
    const ask = ++_keepAwake.asked;
    const state = await api[method](KEEP_AWAKE_PATH, body);
    if (ask < _keepAwake.applied) return;
    _keepAwake.applied = ask;
    _applyKeepAwake(state);
}

const KEEP_AWAKE_RECHECK_MS = 5000;

async function loadKeepAwake() {
    try {
        await _askKeepAwake('get');
    } catch (e) {
        console.error('Failed to load Keep Awake:', e);
    }
}

/**
 * Show a state, and set the timer for its end: the server sends no event when
 * a hold runs out. At the end the page asks the server, because another
 * Jacked server on the computer may have changed the time. While the server
 * still answers a time that has passed, the page asks again every
 * KEEP_AWAKE_RECHECK_MS.
 */
function _applyKeepAwake(state) {
    _keepAwake.state = state;
    clearTimeout(_keepAwake.endTimer);
    _keepAwake.endTimer = null;
    if (state.active && state.until) {
        const left = new Date(state.until).getTime() - Date.now();
        _keepAwake.endTimer = setTimeout(loadKeepAwake, left > 0 ? left + 500 : KEEP_AWAKE_RECHECK_MS);
    }
    // The server repeats an error in each answer until a change works.
    if (state.error !== _keepAwake.shownError) _showKeepAwakeError(state.error);
    _renderKeepAwake();
}

function _showKeepAwakeError(message) {
    _keepAwake.shownError = message;
    if (message) showToast(message, 'error', 8000);
}

/** Run a menu choice. A failure leaves the button on the last known state. */
async function chooseKeepAwake(choice) {
    if (_keepAwake.busy) return;
    const { method, body } = keepAwakeRequest(choice);
    // Close first: an item that is disabled while it has the focus loses it.
    closeKeepAwakeMenu(true);
    _setKeepAwakeBusy(true);
    try {
        await _askKeepAwake(method, body);
    } catch (e) {
        _showKeepAwakeError(e.message || KEEP_AWAKE_FAILED);
        await loadKeepAwake();  // the change may have landed anyway, or the hold may be gone
    } finally {
        _setKeepAwakeBusy(false);
    }
}

// ---------------------------------------------------------------------------
// The button and the menu
// ---------------------------------------------------------------------------

function _keepAwakeItem([choice, text]) {
    const item = document.createElement('button');
    item.className = 'block w-full px-2 py-2 text-xs text-left text-slate-300 hover:bg-slate-700/60 rounded disabled:opacity-40 disabled:cursor-not-allowed focus-visible:outline focus-visible:outline-2 focus-visible:outline-amber-200';
    item.setAttribute('role', 'menuitem');
    item.textContent = text;
    item.addEventListener('click', () => chooseKeepAwake(choice));
    return item;
}

/** Fill the empty menu of index.html: the choices, a divider, Turn off and the note. */
function _fillKeepAwakeMenu(menu) {
    const choices = KEEP_AWAKE_CHOICES.map(_keepAwakeItem);
    const turnOff = _keepAwakeItem(['off', 'Turn off']);
    const divider = document.createElement('div');
    divider.className = 'border-t border-slate-700 my-1';
    divider.setAttribute('role', 'separator');
    const note = document.createElement('p');
    note.id = 'keep-awake-note';
    note.className = 'mt-1 px-2 pt-2 pb-1 border-t border-slate-700 text-[11px] leading-relaxed text-slate-400 text-pretty';
    note.setAttribute('role', 'presentation');
    menu.replaceChildren(...choices, divider, turnOff, note);
    _keepAwake.items = [...choices, turnOff];
}

function _renderKeepAwake() {
    const state = _keepAwake.state;
    const btn = document.getElementById('btn-keep-awake');
    // An app that hosts the dashboard refuses this write (jacked.api.write_gate), so it shows no button.
    const hosted = typeof isHostedDashboard === 'function' && isHostedDashboard();
    btn.classList.toggle('hidden', !state.supported || hosted);
    for (const cls of KEEP_AWAKE_OFF_TONE) btn.classList.toggle(cls, !state.active);
    for (const cls of KEEP_AWAKE_ON_TONE) btn.classList.toggle(cls, state.active);
    document.getElementById('keep-awake-label').textContent = keepAwakeLabel(state);
    document.getElementById('keep-awake-note').textContent = state.note || '';
    _syncKeepAwakeItems();
}

/**
 * Turn off keeps its place and goes gray while there is nothing to turn off:
 * a row that disappears moves the other rows under the pointer. It stays
 * usable after a failure, because it clears the error of the server.
 */
function _syncKeepAwakeItems() {
    const state = _keepAwake.state;
    for (const item of _keepAwake.items) item.disabled = _keepAwake.busy;
    if (state && !state.active && !state.error) _keepAwake.items.at(-1).disabled = true;
}

function _setKeepAwakeBusy(busy) {
    _keepAwake.busy = busy;
    document.getElementById('btn-keep-awake').setAttribute('aria-busy', String(busy));
    _syncKeepAwakeItems();
}

function _keepAwakeMenuIsOpen() {
    return !document.getElementById('keep-awake-menu').classList.contains('hidden');
}

function openKeepAwakeMenu() {
    document.getElementById('keep-awake-menu').classList.remove('hidden');
    document.getElementById('btn-keep-awake').setAttribute('aria-expanded', 'true');
    _moveKeepAwakeFocus(1);
}

function closeKeepAwakeMenu(returnFocus) {
    const btn = document.getElementById('btn-keep-awake');
    document.getElementById('keep-awake-menu').classList.add('hidden');
    btn.setAttribute('aria-expanded', 'false');
    if (returnFocus) btn.focus();
}

// step = 1 (down) or -1 (up), round both ends. From the button, down goes to
// the first item and up to the last one.
function _moveKeepAwakeFocus(step) {
    const items = _keepAwake.items.filter((item) => !item.disabled && !item.classList.contains('hidden'));
    if (!items.length) return;
    const at = items.indexOf(document.activeElement);
    const next = at < 0 ? (step > 0 ? 0 : items.length - 1) : (at + step + items.length) % items.length;
    items[next].focus();
}

function _onKeepAwakeKey(e) {
    if (!_keepAwakeMenuIsOpen()) return;
    if (e.key === 'Escape') {
        // One key, one step: the sidebar of a phone closes on Escape too (sidebar.js).
        e.stopPropagation();
        closeKeepAwakeMenu(true);
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        _moveKeepAwakeFocus(e.key === 'ArrowDown' ? 1 : -1);
    }
}

function bindKeepAwake() {
    const root = document.getElementById('keep-awake');
    _fillKeepAwakeMenu(document.getElementById('keep-awake-menu'));
    document.getElementById('btn-keep-awake').addEventListener('click', () => {
        if (_keepAwakeMenuIsOpen()) closeKeepAwakeMenu(true);
        else openKeepAwakeMenu();
    });

    // On document in the capture phase: a handler that stops the event (a card
    // button, the sidebar) must not leave the menu open. When the focus goes
    // to another control (a click in a field, Tab, Ctrl+K), the menu closes
    // and the focus stays there; any other click gives it back to the button.
    const leaves = (e) => _keepAwakeMenuIsOpen() && !root.contains(e.target);
    document.addEventListener('focusin', (e) => { if (leaves(e)) closeKeepAwakeMenu(false); }, true);
    document.addEventListener('click', (e) => { if (leaves(e)) closeKeepAwakeMenu(true); }, true);
    document.addEventListener('keydown', _onKeepAwakeKey, true);

    // A page in the background can lose its socket and miss a push event.
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') loadKeepAwake();
    });
    loadKeepAwake();
}

// The event has only {active, until}: read the whole state.
jackedWS.on('keep_awake_changed', loadKeepAwake);
document.addEventListener('DOMContentLoaded', bindKeepAwake);
