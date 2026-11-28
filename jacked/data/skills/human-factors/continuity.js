/**
 * human-factors probe A: in-page continuity instrumentation.
 *
 * The file is a self-installing script. Install it BEFORE the app's own scripts run, so the
 * first painted frame is captured:
 *   Playwright MCP  browser_run_code_unsafe:
 *     await page.addInitScript({ path: '<skill dir>/continuity.js' }); await page.goto(URL);
 *   Chrome DevTools MCP  Page.addScriptToEvaluateOnNewDocument with the file's text.
 * Evaluating the file's text after load also installs it, but report().firstFrame is then null
 * and the report says so. Installing twice is safe: the second run keeps the first instance.
 *
 * API, all on window.__hf:
 *   mark(roots?)       tag the visible content nodes under the roots (default: header, nav, main,
 *                      else body) and record the focused field. Call it right before leaving.
 *   check()            which tagged nodes are gone, and whether their text or field came back in
 *                      NEW nodes (remounted) or not at all (removed). The only signal on a soft
 *                      (in-app) navigation, where no return frames exist.
 *   field()            the focused element now: tag, a stable key (name, label, aria-label or
 *                      placeholder, never a generated id), value length, a value fingerprint
 *                      (never the value; none for password, hidden or one-time-code fields),
 *                      caret, inert.
 *   away(ms, how)      hide the page and bring it back. how = "simulate" (the only mode that works
 *                      in automated Chrome: a second tab in front does NOT hide the first page
 *                      there) shadows document.visibilityState and fires blur/visibilitychange,
 *                      waits, then restores them and fires visibilitychange/focus. It then calls
 *                      captureReturn(). To act at the return instant, start it un-awaited:
 *                      `window.__awayP = __hf.away(ms)`, wait ms + 100, act, then await __awayP.
 *   captureReturn()    record what a person sees after a return: the first frame, +300 ms,
 *                      +1500 ms, the focused field at each, and a check() at +1500 ms. Call it
 *                      yourself right after a REAL tab return (a real browser, not automation).
 *   settle()           capture the settled frame now (call after the page is idle).
 *   report()           JSON: events, unexpected layout shifts, large removals, first frame vs
 *                      settled frame, return frames, field state, and mechanical verdicts.
 *   reset()            clear events, shifts, removals, away entries, return frames and field
 *                      snapshots. Keeps the marks, the first frame and the settled frame.
 *
 * Text read by frames skips aria-hidden and opacity:0 subtrees (label swaps, hidden duplicates)
 * and announced indicators (role=status, role=progressbar), which may come and go.
 *
 * FALSE POSITIVES (verify before reporting):
 *   - A remount caused by YOUR action (a click, a submit) is expected. Only remounts after a
 *     return, a restore or a re-check without input count.
 *   - A state change you caused in another tab during away() (a sign-out) fires the verdicts.
 *     Judge whether the page told the person what changed; the remount itself is expected.
 *   - Text that changes because data streamed in (a chat answer, a live count) is not a flash.
 *     A flash is a REPLACEMENT: text shown first, then removed (placeholder, signed-out state,
 *     "Checking...", an empty list that becomes a full one).
 */
(() => {
  if (window.__hf && window.__hf.version) return;
  const now = () => Math.round(performance.now());
  const S = {
    events: [], shifts: [], removals: [], marks: [], firstFrame: null, settled: null,
    restoreFrame: null, preLeaveFrame: null, injectedAt: document.readyState, away: [],
    fieldBefore: null, fieldAtReturn: null, fieldAt1500: null, checkAtReturn: null,
    returnFrame: null, returnFrame300: null, returnFrame1500: null,
  };
  const desc = (el) => {
    if (!el || el.nodeType !== 1) return String(el && el.nodeName);
    const id = el.id ? `#${el.id}` : '';
    const cls = typeof el.className === 'string' && el.className.trim()
      ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '';
    return `${el.tagName.toLowerCase()}${id}${cls}`;
  };
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const textOf = (el) => clean(el && (el.innerText || el.textContent));
  const ROOTS = 'header, [role="banner"], nav, main, [role="main"]';
  const roots = (sel) => {
    const list = [...document.querySelectorAll(sel || ROOTS)];
    // Drop roots nested inside another root, so no text is read twice.
    const top = list.filter((el) => !list.some((o) => o !== el && o.contains(el)));
    return top.length ? top : [document.body];
  };
  const FIELD = 'input, textarea, select, [contenteditable="true"]';
  // A stable key for a form field: React and other frameworks regenerate ids on remount.
  const fieldKey = (el) => {
    if (!el || !el.matches || !el.matches(FIELD)) return null;
    const label = (el.labels && el.labels[0] && textOf(el.labels[0]))
      || el.getAttribute('aria-label')
      || (el.getAttribute('aria-labelledby') || '').split(/\s+/).map((id) => textOf(document.getElementById(id))).join(' ').trim()
      || el.getAttribute('placeholder') || el.name || el.type || '';
    return `[${el.tagName.toLowerCase()}${el.type && el.tagName === 'INPUT' ? ':' + el.type : ''} ${clean(label).slice(0, 60)}]`;
  };
  const fnv = (str) => { let h = 0x811c9dc5; for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193); } return (h >>> 0).toString(16); };
  const fieldState = (el = document.activeElement) => {
    const key = fieldKey(el);
    if (!key) return { tag: el ? el.tagName : null, key: null };
    const val = el.isContentEditable ? textOf(el) : (el.type === 'checkbox' || el.type === 'radio' ? String(el.checked) : (el.value || ''));
    let selStart = null, selEnd = null;
    try { selStart = el.selectionStart ?? null; selEnd = el.selectionEnd ?? null; } catch (_) { /* not a text field */ }
    // Never copy the value itself into the report: fields hold passwords, codes and health
    // details. Length plus a short non-reversible fingerprint is enough to compare.
    const secret = el.type === 'password' || el.type === 'hidden'
      || /^(cc-|one-time-code|current-password|new-password)/.test(el.getAttribute('autocomplete') || '');
    return { tag: el.tagName, key, valueLength: val.length, valueHash: secret ? null : fnv(val), selStart, selEnd, inert: !!el.closest('[inert]') };
  };
  const findField = (key) => key ? [...document.querySelectorAll(FIELD)].find((el) => fieldKey(el) === key) || null : null;
  const isHidden = (el) => {
    for (let a = el; a && a.nodeType === 1; a = a.parentElement) {
      if (a.getAttribute('aria-hidden') === 'true') return true;
      if (getComputedStyle(a).opacity === '0') return true;
    }
    return false;
  };
  const splitLines = (s) => (s || '').split('\n').map((l) => l.trim()).filter((l) => l.length > 1);
  // Lines a person cannot see or that announce progress: kept out of frames.
  const excludedLines = () => {
    const out = new Set();
    for (const el of document.querySelectorAll('[role="status"], [role="progressbar"], [aria-hidden="true"]')) {
      splitLines(el.innerText || el.textContent).forEach((l) => out.add(l));
    }
    for (const el of document.body ? document.body.querySelectorAll('*') : []) {
      if (el.childElementCount > 50) continue;
      if (getComputedStyle(el).opacity === '0') splitLines(el.innerText || el.textContent).forEach((l) => out.add(l));
    }
    return out;
  };
  const indicatorText = () => [...document.querySelectorAll('[role="status"], [role="progressbar"]')]
    .flatMap((el) => splitLines(el.innerText || el.textContent));
  const frame = (label) => {
    const skip = excludedLines();
    return {
      label, t: now(), visibility: document.visibilityState,
      busy: !!document.querySelector('[aria-busy="true"]'),
      indicators: indicatorText().slice(0, 10),
      lines: roots().flatMap((r) => splitLines(r.innerText)).filter((l) => !skip.has(l)).slice(0, 400),
    };
  };
  const labelFor = (el) => (el.matches(FIELD) ? fieldKey(el) : textOf(el).slice(0, 80));
  const MARKABLE = `h1,h2,h3,p,li,label,button,a,td,[role="button"],${FIELD}`;

  const log = (type, extra) => S.events.push({ type, t: now(), visibility: document.visibilityState, ...extra });
  document.addEventListener('visibilitychange', () => log('visibilitychange'), true);
  window.addEventListener('focus', () => log('focus'), true);
  window.addEventListener('blur', () => log('blur'), true);
  window.addEventListener('pagehide', (e) => { log('pagehide', { persisted: e.persisted }); S.preLeaveFrame = frame('pre-leave'); }, true);
  window.addEventListener('pageshow', (e) => {
    log('pageshow', { persisted: e.persisted });
    if (e.persisted) requestAnimationFrame(() => { S.restoreFrame = frame('bfcache-restore'); });
  }, true);
  document.addEventListener('freeze', () => log('freeze'), true);
  document.addEventListener('resume', () => log('resume'), true);
  window.addEventListener('pointerdown', () => log('input', { kind: 'pointerdown' }), true);
  // Printable keys are counted (never recorded) so report() can tell whether keys typed
  // after a return reached the field.
  window.addEventListener('keydown', (e) => log('input', { kind: 'keydown', printable: e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey }), true);

  try {
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) {
        S.shifts.push({
          t: Math.round(e.startTime), value: +e.value.toFixed(4), hadRecentInput: e.hadRecentInput,
          sources: (e.sources || []).slice(0, 3).map((s) => desc(s.node)),
        });
      }
    }).observe({ type: 'layout-shift', buffered: true });
  } catch (_) { S.shiftsUnsupported = true; }

  const captureFirst = () => {
    if (S.firstFrame) return;
    requestAnimationFrame(() => { if (!S.firstFrame) S.firstFrame = frame('first-contentful-paint'); });
  };
  // First-paint timeline: how long each line was on screen during the first 4 s, so a
  // replaced first frame can be measured, not guessed. Cheap frames: no opacity scan.
  S.lineSeen = new Map();
  const quickLines = () => {
    const skip = new Set();
    for (const el of document.querySelectorAll('[aria-hidden="true"]')) splitLines(el.innerText).forEach((l) => skip.add(l));
    return document.body ? roots().flatMap((r) => splitLines(r.innerText)).filter((l) => !skip.has(l)) : [];
  };
  const startTimeline = () => {
    const t0 = now();
    const tick = () => {
      const t = now();
      for (const l of quickLines()) {
        const seen = S.lineSeen.get(l);
        if (seen) seen.last = t; else S.lineSeen.set(l, { first: t, last: t });
      }
      if (t - t0 < 4000) setTimeout(tick, 100); else S.timelineEnd = t;
    };
    tick();
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', startTimeline, { once: true });
    try {
      new PerformanceObserver((list) => {
        if (list.getEntries().some((e) => e.name === 'first-contentful-paint')) captureFirst();
      }).observe({ type: 'paint', buffered: true });
    } catch (_) { document.addEventListener('DOMContentLoaded', captureFirst, { once: true }); }
  }

  const BIG = (n) => n.nodeType === 1 && (n.getElementsByTagName('*').length >= 5 || textOf(n).length >= 40);
  const startMO = () => new MutationObserver((recs) => {
    for (const r of recs) {
      for (const n of r.removedNodes) {
        if (BIG(n)) S.removals.push({ t: now(), node: desc(n), parent: desc(r.target), text: textOf(n).slice(0, 80) });
      }
    }
  }).observe(document.documentElement, { childList: true, subtree: true });
  if (document.documentElement) startMO(); else document.addEventListener('DOMContentLoaded', startMO, { once: true });

  const api = {
    version: 2,
    mark(sel) {
      S.marks = [];
      const seen = new Set();
      for (const root of roots(sel)) {
        for (const el of root.querySelectorAll(MARKABLE)) {
          if (seen.has(el)) continue;
          seen.add(el);
          const r = el.getBoundingClientRect();
          const t = labelFor(el);
          if (r.width > 0 && r.height > 0 && t && !isHidden(el)) S.marks.push({ el, text: t, at: now() });
        }
      }
      S.fieldBefore = fieldState();
      S.preLeaveFrame = frame('pre-leave');
      return S.marks.length;
    },
    check() {
      const gone = S.marks.filter((m) => !m.el.isConnected);
      const present = new Set(roots().flatMap((r) => [...r.querySelectorAll(MARKABLE)].map(labelFor)));
      return {
        marked: S.marks.length,
        disconnected: gone.length,
        remounted: gone.filter((m) => present.has(m.text)).map((m) => m.text).slice(0, 20),
        removed: gone.filter((m) => !present.has(m.text)).map((m) => m.text).slice(0, 20),
      };
    },
    field() { return fieldState(); },
    async away(ms = 35000, how = 'simulate') {
      const start = now();
      if (how === 'simulate') {
        // Own-property shadows on this document only; deleting them restores the real getters.
        Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
        Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
        window.dispatchEvent(new Event('blur'));
        document.dispatchEvent(new Event('visibilitychange'));
        await new Promise((res) => setTimeout(res, ms));
        delete document.visibilityState; delete document.hidden;
        document.dispatchEvent(new Event('visibilitychange'));
        window.dispatchEvent(new Event('focus'));
      }
      const entry = { how, ms, start, returnedAt: now() };
      S.away.push(entry);
      await api.captureReturn();
      return entry;
    },
    async captureReturn() {
      const raf = () => new Promise((res) => requestAnimationFrame(() => res()));
      await raf(); await raf();
      S.returnFrame = frame('return');
      S.fieldAtReturn = fieldState();
      await new Promise((res) => setTimeout(res, 300));
      S.returnFrame300 = frame('return+300ms');
      await new Promise((res) => setTimeout(res, 1200));
      S.returnFrame1500 = frame('return+1500ms');
      S.fieldAt1500 = fieldState();
      // Snapshot the node check now: actions taken after the return must not change it.
      S.checkAtReturn = S.marks.length ? api.check() : null;
      return S.returnFrame.lines.length;
    },
    settle() { S.settled = frame('settled'); return S.settled.lines.length; },
    reset() {
      Object.assign(S, {
        events: [], shifts: [], removals: [], away: [], returnFrame: null, returnFrame300: null,
        returnFrame1500: null, fieldBefore: null, fieldAtReturn: null, fieldAt1500: null,
        checkAtReturn: null, restoreFrame: null,
      });
    },
    report() {
      // When did the page come back? A simulated away() records it; a real tab switch
      // shows as visibilitychange hidden followed by visibilitychange visible.
      let realReturn = null, sawHidden = false;
      for (const e of S.events) {
        if (e.type !== 'visibilitychange') continue;
        if (e.visibility === 'hidden') sawHidden = true;
        else if (sawHidden) realReturn = e.t;
      }
      const simulated = S.away.length ? S.away[S.away.length - 1].returnedAt : null;
      const ret = Math.max(simulated ?? -1, realReturn ?? -1) >= 0 ? Math.max(simulated ?? -1, realReturn ?? -1) : null;
      const realHide = sawHidden && realReturn != null && (simulated == null || realReturn > simulated);
      const left = ret != null;
      const lastInputBefore = (t) => Math.max(-1, ...S.events.filter((e) => e.type === 'input' && e.t <= t).map((e) => e.t));
      const unexpected = S.shifts.filter((s) => !s.hadRecentInput && s.t - lastInputBefore(s.t) > 500);
      // Judge what a person SEES: shifts after the first painted frame of the return.
      // A simulated hide keeps painting while "hidden", so anything before that frame is
      // not something a real user would have seen.
      const rf = S.returnFrame, rf300 = S.returnFrame300, rf1500 = S.returnFrame1500;
      const afterReturn = ret == null ? [] : unexpected.filter((s) => s.t > (rf ? rf.t : ret));
      const pre = S.preLeaveFrame ? S.preLeaveFrame.lines : [];
      const missingAtReturn = rf ? pre.filter((l) => !rf.lines.includes(l)) : null;
      const popIn = rf && rf1500 ? rf1500.lines.filter((l) => !rf.lines.includes(l) && pre.includes(l)) : null;
      const vanishedAfterReturn = rf && rf1500 ? rf.lines.filter((l) => !rf1500.lines.includes(l)) : null;
      const lostForGood = rf1500 ? pre.filter((l) => !rf1500.lines.includes(l)) : null;
      const removalsAfterReturn = ret == null ? [] : S.removals.filter((r) => r.t >= ret);
      const ff = S.firstFrame, st = S.settled;
      const vanished = ff && st ? ff.lines.filter((l) => !st.lines.includes(l)) : null;
      // Content the settled page shows that the first painted frame did not. On a server-rendered
      // page this is a placeholder-then-content flash when the server already knew the state.
      const appeared = ff && st ? st.lines.filter((l) => !ff.lines.includes(l)) : null;
      const restoreGap = S.restoreFrame && S.preLeaveFrame
        ? S.preLeaveFrame.lines.filter((l) => !S.restoreFrame.lines.includes(l)).slice(0, 20) : null;
      const bfcache = S.events.filter((e) => e.type === 'pageshow').map((e) => e.persisted);
      const c = left ? (S.checkAtReturn || (S.marks.length ? api.check() : null)) : (S.marks.length ? api.check() : null);
      // The field the person was in before leaving, found again by its stable key.
      const fb = S.fieldBefore && S.fieldBefore.key ? S.fieldBefore : null;
      const f15 = S.fieldAt1500;
      const sameField = fb && f15 && f15.key === fb.key;
      const fieldNow = fb ? findField(fb.key) : null;
      const valueNow = fieldNow ? fieldState(fieldNow) : null;
      const keysAfterReturn = left ? S.events.filter((e) => e.type === 'input' && e.kind === 'keydown' && e.printable && e.t >= ret).length : 0;
      const ffCleared = ff && st ? ff.indicators.filter((l) => !st.indicators.includes(l)) : null;
      const timelineEnd = S.timelineEnd || now();
      const replacedShown = vanished ? vanished.map((l) => {
        const seen = S.lineSeen.get(l);
        return { line: l, shownMs: seen ? (seen.last === timelineEnd ? null : seen.last - seen.first + 100) : null };
      }) : null;
      return {
        injectedAt: S.injectedAt,
        hide: realHide ? 'real' : (simulated != null ? S.away[S.away.length - 1].how : 'none'),
        events: S.events.slice(-60),
        continuity: c,
        field: { before: fb, atReturn: S.fieldAtReturn, at1500: f15, sameFieldNow: valueNow },
        returnFrames: rf ? {
          busyAtReturn: rf.busy, indicatorsAtReturn: rf.indicators, missingAtReturn: missingAtReturn.slice(0, 20),
          popIn: popIn ? popIn.slice(0, 20) : null, vanishedAfterReturn: vanishedAfterReturn ? vanishedAfterReturn.slice(0, 20) : null,
          lostForGood: lostForGood ? lostForGood.slice(0, 20) : null,
          at300: rf300 ? rf300.lines.length : null,
        } : null,
        shifts: { unexpectedTotal: +unexpected.reduce((a, s) => a + s.value, 0).toFixed(4), afterReturn, all: S.shifts.slice(-30) },
        removalsAfterReturn: removalsAfterReturn.slice(0, 20),
        firstFrame: ff ? { t: ff.t, busy: ff.busy, lines: ff.lines.slice(0, 40) } : null,
        firstFrameVanished: vanished ? vanished.slice(0, 30) : null,
        firstFrameMissing: appeared ? appeared.slice(0, 30) : null,
        firstFrameIndicators: ff ? ff.indicators : null,
        // Status text (role=status/progressbar) on the first frame that is gone once settled.
        // Frames leave it out of lines, so judge it here: a status standing in for state the
        // server already knew ("Checking your sign-in...") is a flash.
        firstFrameIndicatorsCleared: ffCleared,
        firstFrameTimeline: replacedShown,
        bfcache: { pageshowPersisted: bfcache, restoreMissing: restoreGap },
        verdicts: {
          // FAIL signals: what a person sees change after looking back at the page.
          flashOnReturn: left && rf && rf1500 ? (popIn.length > 0 || vanishedAfterReturn.length > 0) : null,
          contentLostOnReturn: left && rf1500 ? lostForGood.length > 0 : null,
          shiftOnReturn: left && rf ? afterReturn.length > 0 : null,
          // FAIL: the person was typing in a field and, after the return, focus is elsewhere,
          // the caret moved, or the field holds less text than before.
          focusLostOnReturn: left && fb && f15 ? !sameField : null,
          caretMovedOnReturn: left && fb && valueNow && fb.selStart != null && valueNow.selStart != null
            ? valueNow.selStart !== fb.selStart + Math.min(keysAfterReturn, Math.max(0, valueNow.valueLength - fb.valueLength)) : null,
          // FAIL: printable keys typed after the return that never reached the field.
          keysLostAtReturn: left && fb && keysAfterReturn > 0 ? (!valueNow || valueNow.valueLength < fb.valueLength + keysAfterReturn) : null,
          valueLostOnReturn: left && fb ? (!valueNow || valueNow.valueLength < fb.valueLength) : null,
          // WARN: same text, new DOM nodes. Invisible by itself; check the field verdicts.
          nodesReplacedOnReturn: left && c ? c.disconnected > 0 : null,
          firstFrameReplaced: vanished ? vanished.length > 0 : null,
          // WARN: judge each firstFrameMissing line. Server-known state (sign-in, saved rows,
          // page chrome) missing on the first frame is a flash; data fetched after paint may be expected.
          firstFrameIncomplete: appeared ? appeared.length > 0 : null,
          bfcacheExercised: bfcache.includes(true),
          bfcacheStateLost: restoreGap ? restoreGap.length > 0 : null,
        },
        notes: [
          !left && S.marks.length ? 'mark() was called but the page never went hidden and came back: the return checks did NOT run (a second tab in front does not hide the page in automated Chrome; use away())' : null,
          left && !rf ? 'no return frame captured: call __hf.captureReturn() right after a real tab return, or the flash verdicts stay null' : null,
          left && !fb ? 'no focused field was recorded by mark(): focus the field the person is typing in, then mark()' : null,
          S.injectedAt !== 'loading' ? 'installed after load: no first frame captured' : null,
          S.shiftsUnsupported ? 'layout-shift observer unsupported in this browser' : null,
          bfcache.length && !bfcache.includes(true) ? 'bfcache NOT exercised (pageshow.persisted false): this is not a pass' : null,
        ].filter(Boolean),
      };
    },
  };
  window.__hf = api;
})();
