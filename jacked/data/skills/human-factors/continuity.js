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
 *   mark(roots?)          tag the visible content nodes under the roots (default: main, [role=main],
 *                         else body). Call it right before leaving the page. Returns the tag count.
 *   check()               which tagged nodes are gone, and whether their text came back in NEW
 *                         nodes (a remount) or not at all (removed).
 *   away(ms, how)         leave and come back without a second tab: how = "simulate" (default)
 *                         overrides document.visibilityState and fires blur/visibilitychange, waits,
 *                         then restores and fires visibilitychange/focus. Prefer a REAL tab switch
 *                         (open a second tab, bring it to front, wait, return) and use this only when
 *                         the tool cannot hide the tab; report() records which one happened.
 *   settle()              capture the settled frame now (call after the page is idle).
 *   report()              JSON: events, unexpected layout shifts, large removals, first frame vs
 *                         settled frame, restore frame after a bfcache return, and mechanical verdicts.
 *   reset()               clear the logs (keeps the observers).
 *
 * FALSE POSITIVES (verify before reporting):
 *   - A remount caused by YOUR action (a click, a submit) is expected. Only remounts after a
 *     return, a restore or a re-check without input count.
 *   - Text that changes because data streamed in (a chat answer, a live count) is not a flash.
 *     A flash is a REPLACEMENT: text shown first, then removed (placeholder, signed-out state,
 *     "Checking...", an empty list that becomes a full one).
 *   - Progress indicators that are announced as such (role=progressbar, role=status, aria-busy)
 *     may appear and go; flag them only when the content under them was unmounted.
 */
(() => {
  if (window.__hf && window.__hf.version) return;
  const now = () => Math.round(performance.now());
  const S = {
    events: [], shifts: [], removals: [], marks: [], firstFrame: null, settled: null,
    restoreFrame: null, preLeaveFrame: null, injectedAt: document.readyState, away: [],
  };
  const desc = (el) => {
    if (!el || el.nodeType !== 1) return String(el && el.nodeName);
    const id = el.id ? `#${el.id}` : '';
    const cls = typeof el.className === 'string' && el.className.trim()
      ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '';
    return `${el.tagName.toLowerCase()}${id}${cls}`;
  };
  const textOf = (el) => (el && (el.innerText || el.textContent) || '').replace(/\s+/g, ' ').trim();
  const roots = (sel) => {
    const list = sel ? [...document.querySelectorAll(sel)]
      : [...document.querySelectorAll('main, [role="main"]')];
    return list.length ? list : [document.body];
  };
  const lines = (root) => textOf(root).length
    ? (root.innerText || '').split('\n').map((l) => l.trim()).filter((l) => l.length > 1) : [];
  // Announced progress indicators (role=status, role=progressbar) are allowed to come and
  // go; their text is kept apart so it never reads as a flash. Alerts stay in.
  const indicatorText = () => new Set([...document.querySelectorAll('[role="status"], [role="progressbar"]')]
    .flatMap((el) => (el.innerText || el.textContent || '').split('\n').map((l) => l.trim()).filter(Boolean)));
  const frame = (label) => {
    const r = roots();
    const ind = indicatorText();
    const all = r.flatMap(lines);
    return {
      label, t: now(), visibility: document.visibilityState,
      busy: !!document.querySelector('[aria-busy="true"]'),
      indicators: [...ind].slice(0, 10),
      lines: all.filter((l) => !ind.has(l)).slice(0, 400),
    };
  };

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
  ['pointerdown', 'keydown'].forEach((t) => window.addEventListener(t, () => log('input', { kind: t }), true));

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
  if (document.readyState === 'loading') {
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
    version: 1,
    mark(sel) {
      S.marks = [];
      for (const root of roots(sel)) {
        for (const el of root.querySelectorAll('h1,h2,h3,p,li,label,button,a,input,textarea,select,[role="button"],td')) {
          const r = el.getBoundingClientRect();
          const t = el.matches('input,textarea,select') ? `[${el.tagName.toLowerCase()} ${el.name || el.id || el.type}]` : textOf(el).slice(0, 80);
          if (r.width > 0 && r.height > 0 && t) S.marks.push({ el, text: t, at: now() });
        }
      }
      S.preLeaveFrame = frame('pre-leave');
      return S.marks.length;
    },
    check() {
      const gone = S.marks.filter((m) => !m.el.isConnected);
      const present = new Set(roots().flatMap((r) => [...r.querySelectorAll('h1,h2,h3,p,li,label,button,a,td')].map((e) => textOf(e).slice(0, 80))));
      return {
        marked: S.marks.length,
        disconnected: gone.length,
        remounted: gone.filter((m) => present.has(m.text)).map((m) => m.text).slice(0, 20),
        removed: gone.filter((m) => !present.has(m.text)).map((m) => m.text).slice(0, 20),
      };
    },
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
    // Frames a person sees after coming back: the first painted frame, then 300 ms and
    // 1500 ms later. Call it right after a REAL tab return too (away() calls it itself).
    async captureReturn() {
      const raf = () => new Promise((res) => requestAnimationFrame(() => res()));
      await raf(); await raf();
      S.returnFrame = frame('return');
      await new Promise((res) => setTimeout(res, 300));
      S.returnFrame300 = frame('return+300ms');
      await new Promise((res) => setTimeout(res, 1200));
      S.returnFrame1500 = frame('return+1500ms');
      return S.returnFrame.lines.length;
    },
    settle() { S.settled = frame('settled'); return S.settled.lines.length; },
    reset() { S.events = []; S.shifts = []; S.removals = []; S.away = []; },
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
      const c = S.marks.length ? api.check() : null;
      return {
        injectedAt: S.injectedAt,
        hide: realHide ? 'real' : (simulated != null ? S.away[S.away.length - 1].how : 'none'),
        events: S.events.slice(-60),
        continuity: c,
        returnFrames: rf ? {
          busyAtReturn: rf.busy, missingAtReturn: missingAtReturn.slice(0, 20),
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
        bfcache: { pageshowPersisted: bfcache, restoreMissing: restoreGap },
        verdicts: {
          // FAIL signals: what a person sees change after looking back at the page.
          flashOnReturn: left && rf && rf1500 ? (popIn.length > 0 || vanishedAfterReturn.length > 0) : null,
          contentLostOnReturn: left && rf1500 ? lostForGood.length > 0 : null,
          shiftOnReturn: left && rf ? afterReturn.length > 0 : null,
          // WARN signal: same text, new DOM nodes. Invisible by itself, but it drops focus,
          // caret, scroll and uncontrolled input state for a person mid-task.
          nodesReplacedOnReturn: left && c ? c.disconnected > 0 : null,
          firstFrameReplaced: vanished ? vanished.length > 0 : null,
          // WARN: judge each line. Server-known state (sign-in, saved rows, page chrome) missing on
          // the first frame is a flash; data the client fetches after paint may be expected.
          firstFrameIncomplete: appeared ? appeared.length > 0 : null,
          bfcacheExercised: bfcache.includes(true),
          bfcacheStateLost: restoreGap ? restoreGap.length > 0 : null,
        },
        notes: [
          !left ? 'the page never went hidden and came back: the return checks did NOT run (a second tab in front does not hide the page in automated Chrome; use away())' : null,
          left && !rf ? 'no return frame captured: call __hf.captureReturn() right after a real tab return, or the flash verdicts stay null' : null,
          S.injectedAt !== 'loading' ? 'installed after load: no first frame captured' : null,
          S.shiftsUnsupported ? 'layout-shift observer unsupported in this browser' : null,
          bfcache.length && !bfcache.includes(true) ? 'bfcache NOT exercised (pageshow.persisted false): this is not a pass' : null,
        ].filter(Boolean),
      };
    },
  };
  window.__hf = api;
})();
