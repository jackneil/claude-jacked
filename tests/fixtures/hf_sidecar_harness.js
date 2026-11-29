// Behavioral harness for jacked/data/skills/human-factors/continuity.js.
//
// A small fake DOM, just large enough to drive the sidecar's real capture paths: away(),
// captureReturn() and its three frames, mark()/check(), the frozen field snapshot, the
// first-paint timeline and report(). Timers are real (the sidecar waits 300 ms and 1500 ms
// after a return), so each scenario takes about two seconds.
//
// Usage: node hf_sidecar_harness.js <continuity.js> <scenario>
// Prints one JSON line with the values the Python test asserts on, then exits.
'use strict';
const [sidecar, scenario] = process.argv.slice(2);

// ---- selectors: tag, [attr], [attr="v"], tag[attr="v"], comma lists ----
function parseOne(sel) {
  const m = /^([a-z0-9*]+)?((?:\[[^\]]+\])*)$/i.exec(sel.trim());
  if (!m) throw new Error(`fake DOM cannot match selector: ${sel}`);
  const attrs = [...(m[2] || '').matchAll(/\[([a-z-]+)(?:="([^"]*)")?\]/gi)].map((a) => [a[1], a[2]]);
  return { tag: m[1] && m[1] !== '*' ? m[1].toUpperCase() : null, attrs };
}
function matches(el, sel) {
  return sel.split(',').some((part) => {
    const { tag, attrs } = parseOne(part);
    if (tag && el.tagName !== tag) return false;
    return attrs.every(([k, v]) => (v === undefined ? el.getAttribute(k) !== null : el.getAttribute(k) === v));
  });
}

const observers = { mutation: [], perf: {} };
class FakeElement {
  constructor(tag, attrs = {}, text = '') {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.nodeName = this.tagName;
    this.attrs = { ...attrs }; this.ownText = text; this.children = []; this.parentElement = null;
    this.className = attrs.class || ''; this.id = attrs.id || ''; this.name = attrs.name || '';
    this.type = attrs.type || (this.tagName === 'INPUT' ? 'text' : (this.tagName === 'TEXTAREA' ? 'textarea' : undefined));
    this.value = attrs.value || ''; this.selectionStart = null; this.selectionEnd = null;
    this.maxLength = attrs.maxlength ? Number(attrs.maxlength) : -1; this.labels = []; this.isContentEditable = false;
  }
  get isConnected() { let a = this; while (a.parentElement) a = a.parentElement; return a === document.documentElement; }
  get childElementCount() { return this.children.length; }
  get innerText() { return [this.ownText, ...this.children.map((c) => c.innerText)].filter(Boolean).join('\n'); }
  get textContent() { return this.innerText; }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? String(this.attrs[k]) : null; }
  setAttribute(k, v) { this.attrs[k] = v; }
  matches(sel) { return matches(this, sel); }
  closest(sel) { for (let a = this; a; a = a.parentElement) if (a.matches(sel)) return a; return null; }
  *walk() { for (const c of this.children) { yield c; yield* c.walk(); } }
  querySelectorAll(sel) { return [...this.walk()].filter((e) => e.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  getElementsByTagName() { return [...this.walk()]; }
  getBoundingClientRect() { return { width: 10, height: 10 }; }
  append(...kids) { for (const k of kids) { k.parentElement = this; this.children.push(k); } return this; }
  remove() {
    const p = this.parentElement; if (!p) return;
    p.children = p.children.filter((c) => c !== this); this.parentElement = null;
    for (const cb of observers.mutation) cb([{ removedNodes: [this], target: p }]);
  }
  replaceWith(next) { const p = this.parentElement; const i = p.children.indexOf(this); this.remove(); next.parentElement = p; p.children.splice(i, 0, next); }
}
const h = (tag, attrs, text, kids = []) => new FakeElement(tag, attrs, text).append(...kids);

class FakeDocument {
  constructor() { this.vis = 'visible'; this.listeners = {}; this.readyState = 'complete'; this.activeElement = null; }
  get visibilityState() { return this.vis; }
  get hidden() { return this.vis === 'hidden'; }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  dispatchEvent(e) { for (const f of this.listeners[e.type] || []) f(e); }
  querySelectorAll(sel) { return [this.documentElement, ...this.documentElement.walk()].filter((e) => e.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  getElementById(id) { return this.querySelectorAll('*').find((e) => e.id === id) || null; }
}
const winListeners = {};
global.Event = class { constructor(type) { this.type = type; } };
global.document = new FakeDocument();
global.window = {
  addEventListener(t, f) { (winListeners[t] ||= []).push(f); },
  dispatchEvent(e) { for (const f of winListeners[e.type] || []) f(e); },
  requestAnimationFrame: (f) => setTimeout(() => f(performance.now()), 16),
  setTimeout, getComputedStyle: (el) => ({ opacity: el.getAttribute('data-opacity') || '1' }),
};
global.requestAnimationFrame = window.requestAnimationFrame;
global.getComputedStyle = window.getComputedStyle;
global.MutationObserver = class { constructor(cb) { this.cb = cb; } observe() { observers.mutation.push(this.cb); } };
global.PerformanceObserver = class {
  constructor(cb) { this.cb = cb; }
  observe(o) { (observers.perf[o.type] ||= []).push(this.cb); }
};
const emitPerf = (type, entries) => { for (const cb of observers.perf[type] || []) cb({ getEntries: () => entries }); };

// Every sidecar frame() starts by reading the excluded lines with exactly this selector, so
// counting it counts frames. Scenarios act after a given frame instead of after a sleep, which
// keeps them right on a loaded machine where timers fire late.
const FRAME_SELECTOR = '[role="status"], [role="progressbar"], [aria-hidden="true"]';
let frames = 0;
const frameHooks = [];
// Each first-paint timeline tick reads exactly this selector (quickLines), so it counts ticks.
const TICK_SELECTOR = '[aria-hidden="true"]';
let ticks = 0;
let slowTickAt = 0;
const tickHooks = [];
const docQSA = FakeDocument.prototype.querySelectorAll;
FakeDocument.prototype.querySelectorAll = function (sel) {
  if (sel === FRAME_SELECTOR) {
    frames += 1;
    for (const hook of frameHooks.filter((x) => x.at === frames)) setTimeout(hook.fn, 0);
  }
  if (sel === TICK_SELECTOR) {
    ticks += 1;
    // A scenario can make one sample slow, the way a heavy page would.
    if (slowTickAt === ticks) { const end = Date.now() + 80; while (Date.now() < end) { /* busy */ } }
    for (const hook of tickHooks.filter((x) => x.at === ticks)) setTimeout(hook.fn, 0);
  }
  return docQSA.call(this, sel);
};
/** Run fn just after the k-th frame from now (k = 1 is the return frame after away()). */
const afterFrames = (k, fn) => frameHooks.push({ at: frames + k, fn });
/** Resolve after the k-th first-paint timeline tick from now, or after ms if the timeline stopped. */
const afterTicks = (k, ms) => new Promise((res) => { tickHooks.push({ at: ticks + k, fn: res }); setTimeout(res, ms); });
const body = h('body');
document.documentElement = h('html', {}, '', [body]);
document.body = body;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const key = (k) => window.dispatchEvent(Object.assign(new Event('keydown'), { key: k, ctrlKey: false, metaKey: false, altKey: false }));
const field = (tag, label, value, attrs = {}) => {
  const el = h(tag, { 'aria-label': label, ...attrs });
  el.value = value; el.selectionStart = value.length; el.selectionEnd = value.length;
  return el;
};
const install = () => require(sidecar);
const out = (o) => { console.log(JSON.stringify(o)); process.exit(0); };

const scenarios = {
  // Field verdicts read the +1500 ms snapshot: an edit after it must not change them.
  async postCaptureEditIsStable() {
    const ta = field('textarea', 'Your history', 'abc');
    body.append(h('main', {}, '', [ta])); document.activeElement = ta;
    install(); window.__hf.mark();
    await window.__hf.away(100);
    ta.value = ''; ta.selectionStart = ta.selectionEnd = 0; // the person clears it later
    const r = window.__hf.report();
    out({ lost: r.verdicts.valueLostOnReturn, changed: r.verdicts.valueChangedOnReturn, live: r.field.liveNow.valueLength });
  },
  // Typing over a selection replaces it: not a lost key, not a moved caret.
  async selectionReplaceIsNotKeyLoss() {
    const ta = field('textarea', 'Your history', 'hello world');
    ta.selectionStart = 0; ta.selectionEnd = 5;
    body.append(h('main', {}, '', [ta])); document.activeElement = ta;
    install(); window.__hf.mark();
    afterFrames(1, () => { key('x'); key('y'); ta.value = 'xy world'; ta.selectionStart = ta.selectionEnd = 2; });
    await window.__hf.away(100);
    const v = window.__hf.report().verdicts;
    out({ keysLost: v.keysLostAtReturn, caret: v.caretMovedOnReturn, lost: v.valueLostOnReturn });
  },
  // The app remounts the field at the return: focus and the keys typed into it are lost.
  async remountLosesKeys() {
    const ta = field('textarea', 'Your history', 'abc');
    const main = h('main', {}, '', [ta]);
    body.append(main); document.activeElement = ta;
    install(); window.__hf.mark();
    afterFrames(1, () => {
      const again = field('textarea', 'Your history', 'abc');
      ta.replaceWith(again); document.activeElement = body;
      key('Z'); key('Z');
    });
    await window.__hf.away(100);
    const v = window.__hf.report().verdicts;
    out({ keysLost: v.keysLostAtReturn, focus: v.focusLostOnReturn, remount: v.nodesReplacedOnReturn });
  },
  // Same length, different text, no keys: the value changed under the person.
  async sameLengthReplaceIsCaught() {
    const ta = field('textarea', 'Your history', 'abc');
    body.append(h('main', {}, '', [ta])); document.activeElement = ta;
    install(); window.__hf.mark();
    afterFrames(1, () => { ta.value = 'xyz'; });
    await window.__hf.away(100);
    const v = window.__hf.report().verdicts;
    out({ changed: v.valueChangedOnReturn, lost: v.valueLostOnReturn });
  },
  // Gone at +300 ms and back by +1500 ms: a flicker the end frames alone would miss.
  async dipAt300IsAFlash() {
    const row = h('p', {}, 'Saved rows: 3');
    const main = h('main', {}, '', [h('h1', {}, 'Your account'), row]);
    body.append(main);
    install(); window.__hf.mark();
    // Gone just after the return frame, back just after the +300 ms frame.
    afterFrames(1, () => { row.ownText = ''; });
    afterFrames(2, () => { row.ownText = 'Saved rows: 3'; });
    await window.__hf.away(100);
    const r = window.__hf.report();
    out({ flash: r.verdicts.flashOnReturn, dipped: r.returnFrames.dippedAt300, lost: r.verdicts.contentLostOnReturn });
  },
  // Frames keep every line: line 550 of 600 must still be compared.
  async framesAreNotCapped() {
    const main = h('main', {}, '', Array.from({ length: 600 }, (_, i) => h('p', {}, `Row ${i}`)));
    body.append(main);
    install();
    const settled = window.__hf.settle();
    window.__hf.mark();
    afterFrames(1, () => { main.children[550].ownText = ''; });
    await window.__hf.away(100);
    const r = window.__hf.report();
    out({ settled, lostForGood: r.returnFrames.lostForGood });
  },
  // Nested roots are read once: a nav inside a header must not double its text.
  async nestedRootsReadOnce() {
    body.append(h('header', {}, '', [h('nav', {}, '', [h('a', {}, 'Home')])]), h('main', {}, '', [h('p', {}, 'Body text')]));
    install();
    const n = window.__hf.settle();
    out({ lines: n });
  },
  // A placeholder on the first painted frame, replaced after load: measured, then redacted.
  async firstFrameReplacedAndRedacted() {
    document.readyState = 'loading';
    const status = h('p', {}, 'Checking your sign-in');
    const ta = field('textarea', 'Notes for Jane Example', 'x');
    body.append(h('main', {}, '', [status, ta])); document.activeElement = ta;
    install();
    document.dispatchEvent(new Event('DOMContentLoaded'));
    const firstFrameTaken = new Promise((res) => afterFrames(1, res));
    emitPerf('paint', [{ name: 'first-contentful-paint' }]);
    await firstFrameTaken;
    // Replace the text only after three more timeline ticks saw it (ticks are >= 100 ms apart).
    // If the timeline stopped itself, the fallback fires and the report must say so.
    await afterTicks(3, 4000); status.ownText = 'Welcome back';
    await wait(300);
    window.__hf.settle();
    window.__hf.mark(); const p = window.__hf.away(50); await p;
    const r = window.__hf.report();
    const red = window.__hf.report({ redact: true });
    out({
      replaced: r.verdicts.firstFrameReplaced, timeline: r.firstFrameTimeline,
      timelineStopped: r.notes.some((n) => n.includes('timeline stopped early')),
      plainHasAll: ['Checking', 'Welcome', 'Jane'].every((w) => JSON.stringify(r).includes(w)),
      redactedLeaks: ['Checking', 'Welcome', 'Jane'].some((w) => JSON.stringify(red).includes(w)),
      redactedShape: red.firstFrameVanished && red.firstFrameVanished[0],
    });
  },
  // Secret-looking fields are never fingerprinted; ordinary ones are, with a per-install salt.
  async secretFieldsHaveNoFingerprint() {
    const otp = field('input', 'Code', '482913', { name: 'otp' });
    const cc = field('input', 'Card', '4111111111111111', { autocomplete: 'billing cc-number' });
    const pin = field('input', 'Pin', '1234', { inputmode: 'numeric', maxlength: '4' });
    const note = field('textarea', 'Notes', '482913');
    const ship = field('input', 'Shipping', '12 Main St', { name: 'shipping_address' });
    const zip = field('input', 'Zip', '29401', { name: 'zipcode' });
    const otc = field('input', 'Code', '1234', { id: 'oneTimeCode' });
    body.append(h('main', {}, '', [otp, cc, pin, note, ship, zip, otc]));
    install();
    const hashOf = (el) => { document.activeElement = el; return window.__hf.field().valueHash; };
    const unkeyed = require('crypto').createHash('sha256').update('482913').digest('hex').slice(0, 16);
    out({ otp: hashOf(otp), cc: hashOf(cc), pin: hashOf(pin), note: hashOf(note), unsalted: unkeyed,
      ship: hashOf(ship), zip: hashOf(zip), otc: hashOf(otc) });
  },
  // A sample over its 50 ms budget stops the timeline; lines still showing read as unknown.
  async timelineStopsHonestly() {
    document.readyState = 'loading';
    const status = h('p', {}, 'Checking your sign-in');
    body.append(h('main', {}, '', [status]));
    install();
    slowTickAt = ticks + 2;
    document.dispatchEvent(new Event('DOMContentLoaded'));
    emitPerf('paint', [{ name: 'first-contentful-paint' }]);
    await wait(600); status.ownText = 'Welcome back';
    await wait(200);
    window.__hf.settle();
    const r = window.__hf.report();
    out({ shownMs: r.firstFrameTimeline[0].shownMs, note: r.notes.some((n) => n.includes('timeline stopped early')) });
  },
  // check() and field() redact on request, like report().
  async checkAndFieldRedact() {
    const ta = field('textarea', 'Notes for Jane Example', 'x');
    const item = h('li', {}, 'Jane Example, metformin 500 mg');
    const main = h('main', {}, '', [ta, item]);
    body.append(main); document.activeElement = ta;
    install(); window.__hf.mark();
    item.remove(); main.append(h('li', {}, 'Jane Example, metformin 500 mg'));
    const plain = JSON.stringify([window.__hf.check(), window.__hf.field()]);
    const red = JSON.stringify([window.__hf.check({ redact: true }), window.__hf.field({ redact: true })]);
    out({ plainHasName: plain.includes('Jane'), redactedHasName: red.includes('Jane'), remounted: window.__hf.check({ redact: true }).remounted.length });
  },
  // window.__hf cannot be replaced or patched by a page script after install.
  async apiIsLocked() {
    body.append(h('main', {}, '', [h('p', {}, 'x')]));
    install();
    const first = window.__hf;
    try { window.__hf = { version: 99 }; } catch (_) { /* strict-mode assignment throws */ }
    let patched = true; try { window.__hf.report = () => ({ forged: true }); } catch (_) { patched = false; }
    delete require.cache[require.resolve(sidecar)]; install();
    const d = Object.getOwnPropertyDescriptor(window, '__hf');
    out({ same: window.__hf === first, version: window.__hf.version, configurable: d.configurable, writable: d.writable,
      forged: !!window.__hf.report().forged, patched });
  },
};

if (!scenarios[scenario]) { console.error(`unknown scenario ${scenario}`); process.exit(2); }
scenarios[scenario]().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
