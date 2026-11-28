---
name: human-factors
description: Use when a change touches sign-in, sessions, drafts, navigation, Back/Forward, tab return, offline, consent or a third-party handoff (OAuth, EHR, payment, email link), when a flow "flashes", loses what the user typed, or dead-ends after a refusal, or when someone asks whether a flow works the way a person expects. Also use for a cognitive walkthrough or use-error review of critical tasks.
---

First, check if a repo-scoped version exists in the current project:
1. If `.claude/skills/human-factors/SKILL.md` exists (Glob) → read and follow it instead of this file.
Otherwise follow the engine below.

<!-- ENGINE -->

# Human factors probes: act like the person, then measure what they saw

Most flow bugs that escape review are not judgment failures. Nobody performed the action that
shows them: leave the tab and come back, press Back, wait past a timer, click Deny, or arrive at
an empty or refused state. Code reading and a single happy-path click cannot see these bugs.
This skill gives each of those actions a procedure and a mechanical pass/fail.

**Rule:** a finding is CONFIRMED only when you performed the action in a browser and recorded
what happened (`confirmed_by_acting: true`). A finding from reading code or reasoning is a
HYPOTHESIS (`confirmed_by_acting: false`) until you act it out. Report both kinds; label each.

## Repo Config

When this file is a repo copy with a `## Repo Config` section, use that config and skip detection:

| Slot | Use |
| --- | --- |
| `## Personas` | The people who use this product. Use these, not a generic pool. |
| `## Critical Tasks` | Task, use error, harm, severity. Probe D walks these first. |
| `## Seed Accounts` | The command that creates test accounts on a local instance. Run it; do not ask for a login. |
| `## Recheck Window` | How long the app trusts a session or owner check before it re-checks (for example 30 s). Probe A leaves the tab for longer than this. |
| `## Vendor Handoffs` | Every third-party redirect or popup (OAuth, EHR, payment). Probe C covers each one. |
| `## Copy & Intake Rules` | Rules for warnings, disclaimers and data entry, quoted verbatim. Probe E checks against them. |

A missing slot is filled by Step 0. The config is a cache of Step 0, not a replacement for it:
if the change adds a flow, a role or a handoff the config does not list, add it to this run.

## Step 0: Learn what the product is for

The probes are the same in every repo. What they protect is not. Before you probe, write a
short product brief, from the repo's own words, not from guesses:

1. **Purpose.** Read `README.md`, `CLAUDE.md`/`AGENTS.md`, product docs, the landing page copy
   and the route list. Write one sentence: who uses this, to do what, and what goes wrong for
   them if it fails. Quote the source line.
2. **Personas.** List 2-5 real user types from roles in the code (auth roles, account types,
   route groups such as `/admin`, `/pro`, `/patient`) and from the docs. For each: what they
   know, what they do not know, their device and setting, their time pressure.
3. **Critical tasks.** From the purpose, list the tasks where a use error loses work, costs
   money, blocks the person, or causes harm: sign-in and recovery, payment, data import,
   consent, anything irreversible, anything the product promises to keep. Write each as
   `task (the person's goal) | possible use error | harm | severity 1-4`.
4. **Handoffs.** Grep for `redirect_uri`, `/authorize`, `window.open(`, `location.assign(`,
   `checkout`, `mailto:`, magic-link and webhook return routes. Each one is a probe C target.
5. **Timers and persistence.** Grep for `visibilitychange`, `pageshow`, `sessionStorage`,
   `localStorage`, `setTimeout`/`setInterval` TTLs and session lifetimes. The shortest
   re-check on return is the recheck window (default 35 s). What the product promises to keep
   (a draft, a cart, a chat) is what probe A must prove survives.
6. **Copy rules.** Quote any rule the team wrote about wording, warnings, disclaimers or data
   entry, verbatim with its file:line. Do not write new ones.

Then rank the work: the critical tasks the change touches come first, then the flows that
hold what the product promises to keep, then everything else. A tool for clinicians at a
bedside and a game for teenagers fail people in different places; the brief is what makes
the same five probes look in the right places.

## Step 1: Isolate first (fail closed)

**Isolate → PROVE it → only THEN drive every flow fully.** Probes B, C and D submit forms,
sign in, decline consent and create records. **First get an isolated copy** (best available):
(1) a PR / preview / ephemeral deploy; (2) a local dev server with a local DB and seed data;
(3) a disposable staging. **Before the first write you are READ-ONLY until you affirmatively
confirm ALL of:** (a) **host** is `localhost`/`127.0.0.1`/the EXACT preview URL, never the prod
domain; (b) **DB**: the running PROCESS is on a local or throwaway DB, read from the live
process (`ps eww <pid>`, `/proc/<pid>/environ`) or an app endpoint, NOT a dotfile; (c)
**outbound side-effects**: email, SMS, payment, webhook and EHR integrations are sandboxed or
disabled; (d) **you started it**: a server you merely found listening is not proof. ANY doubt →
it's production, stay read-only. Probes A and E are read-only safe on any target. Forced onto
production? Run A and E only and say that B, C and D need an isolated instance.

Keep the PID of every server you start and stop it by PID. Never `pkill -f` a generic pattern.

## Step 2: Install the continuity sidecar

`continuity.js` sits beside this file: `.claude/skills/human-factors/continuity.js` in a repo
copy, `~/.claude/skills/human-factors/continuity.js` after `jacked install`, or
`~/.agents/skills/human-factors/continuity.js` under Codex. It is self-installing. Install it
before the page's own scripts run, so it sees the first painted frame:

```js
// Playwright MCP: browser_run_code_unsafe
async (page) => {
  const p = await page.context().newPage();
  await p.addInitScript({ path: '/Users/<you>/.claude/skills/human-factors/continuity.js' });
  await p.goto('http://localhost:3000/the-page', { waitUntil: 'load' });
  await p.waitForTimeout(5000);
  return p.evaluate(() => { window.__hf.settle(); return window.__hf.report(); });
}
```

Chrome DevTools MCP: pass the file's text to `Page.addScriptToEvaluateOnNewDocument`, or
evaluate the text after load (the report then says the first frame was not captured).

`window.__hf` API: `mark()` tags visible content before you leave; `away(ms)` hides the page
and brings it back; `captureReturn()` records the frames after a real return; `settle()` takes
the settled frame; `report()` returns events, layout shifts, removals, frames and `verdicts`.

**Tool limits you must work around (verified):**
- In automated Chrome a second tab in front does NOT hide the first page. `visibilityState`
  stays `visible`, even with `bringToFront()` and CDP focus emulation off. Use `__hf.away(ms)`,
  which shadows `document.visibilityState` and fires the real events. The report labels it
  `hide: "simulate"`.
- On localhost a remount finishes before the first return frame, so a real flash is invisible.
  Add production-like latency to API calls BEFORE you leave the page:
  `await p.route('**/api/**', async (r) => { await p.waitForTimeout(400); await r.continue(); });`
  Without it the probe misses flashes that users see.
- Dev servers often send `Cache-Control: no-store`, which disables the back-forward cache.
  `bfcacheExercised: false` is "not tested", never a pass.

## The five probes

Run A and E on every page the change touches. Run B and C on every branch and handoff the
change touches. Run D on the critical tasks the change touches, or all of them before a release.

### Probe A: Return-path continuity

1. Sign in as a seeded persona. Bring the page to a mid-task state: text typed, a box ticked,
   a list scrolled.
2. Record the focused element, its value and its caret (`selectionStart`).
3. Add API latency (Step 2). Call `__hf.mark()`.
4. `await __hf.away(10000)`, then report. Repeat with `await __hf.away(<Recheck Window + 5 s>)`.
5. Read focus, value and caret again.
6. Back/Forward: navigate to another page, `page.goBack()`, wait, report. Then `page.goForward()`.
7. Reload the page. Is the work still there, as the product promises?
8. Open the same page in a second tab, change the state there, return to the first tab with
   `away()`. Does the first tab show the new state, or a stale one with no notice?

**FAIL** (each one is a finding): `verdicts.flashOnReturn` (content went away and came back, or
appeared late, after the person looked back), `contentLostOnReturn`, `shiftOnReturn` (layout
moved without input), `bfcacheStateLost`, typed text or a ticked box lost, a stale second-tab
state with no notice. **WARN, then judge:** `nodesReplacedOnReturn` (same text, new DOM
nodes). It is invisible by itself, but check step 5: lost focus or caret is a finding.

### Probe A2: First frame

Load each touched page cold with the sidecar installed and latency on. Wait for idle, call
`settle()`, read the report. **FAIL:** `firstFrameReplaced` (text shown first, then removed,
such as "Loading...", a signed-out header, an empty list that fills). **WARN, then judge each
line:** `firstFrameMissing`. Server-known state (sign-in, saved rows, page chrome) missing from
the first frame is a flash. Data the client fetches after paint can be expected; say which.

### Probe B: Outcome branches

1. Read the route handlers and server actions for the change. List every branch that is not
   the happy path: refused (401, 403, 429, captcha), failed (5xx, network error, timeout),
   empty ("0 found"), partial (some rows failed), and an error inside a 200 body
   (`{ ok: false }`, `{ error }`).
2. Make each branch happen: seed the state, or answer the request with `page.route(...).fulfill`.
3. Act as the persona, then look at the viewport.

**FAIL:** nothing visible changes (a silent no-op); the notice is below the fold or in a closed
panel; the notice does not say what happened AND what to do next; a refusal leaves a disabled
control with no reason; an empty result looks the same as "still loading". The notice must be
announced (`role="status"`/`role="alert"`, or focus moves to it).

### Probe C: Handoffs and interruptions

For every vendor handoff and long-running step:
1. **Approve** and **Deny** at the vendor (use the vendor sandbox and its published test
   accounts). **Cancel**: close the popup or press Back on the vendor page. **Error**: return
   with `?error=access_denied` and with a malformed `state`.
2. **Idle**: stop at each step for longer than its timer. Use `page.clock` to run our own
   timers fast in the per-change run. Real vendor idles (10 to 30 minutes on a consent screen)
   run before a release only, and are reported as not run otherwise.
3. **Abandon**: leave the flow half done, come back later through the normal entry point.

**FAIL:** the person lands somewhere other than the step they left; a deny or cancel shows
nothing, or shows a raw error; a stale consent screen accepts input and then fails; abandoned
work is gone with no notice; a retry needs steps the screen does not show.

### Probe D: Driven cognitive walkthrough of critical tasks

Follow `references/walkthrough.md`. For each critical task and each persona that does it:
split the task into steps (one step = one decision), then at each step ask the four questions
and the perception / cognition / action split, and PERFORM the step in the browser before you
answer. Record close calls (the persona nearly took the wrong action) and repeated attempts.
Every "no" must be confirmed by acting; otherwise label it a hypothesis. Do not fix as you go.

This is UI judgment. When you fan out one agent per task × persona, run those agents on the
best available model, and give each the isolation gate and the PID rule verbatim.

### Probe E: Decision-point copy and intake

Read-only. At each decision point the change touches:
- What does the person read before the FIRST action? Is the one thing they must know there?
- Is each warning, consent line or disclaimer next to the decision it governs, and only there?
  The same warning repeated on every screen trains people to skip it.
- Does each label and button say what will happen ("Delete prep sheet"), not a generic verb?
- Does data entry follow the repo's `## Copy & Intake Rules`? Quote the rule you check against.

**Boundary:** human factors standards (FDA human factors guidance, IEC 62366-1, NISTIR 7804-1)
are a source of METHOD only. Never add a warning, a consent step, a disclaimer or a form field
because a standard mentions one. The repo's own copy and intake rules govern what the product
says. Report a gap against those rules; do not invent new ones.

## Findings

One row per finding:

| Field | Content |
| --- | --- |
| `probe` | A, A2, B, C, D or E |
| `page` | URL and the state it was in |
| `persona` | Who was acting |
| `steps` | Exact actions, in order, including waits and latency |
| `expected` | What the person expects to see |
| `observed` | What happened, quoted or measured |
| `evidence` | Screenshot path and the `__hf.report()` excerpt |
| `confirmed_by_acting` | `true` only when you performed the action |
| `severity` | 0 not a problem, 1 cosmetic, 2 minor, 3 major, 4 blocks the task or risks harm |

Write the report as HTML (`tmp/human-factors/<date>-report.html`) with the findings table, the
probes run, the probes NOT run and why, and the tool limits that applied. Agent walks are
formative: they find problems. They never replace summative validation with real users.

## Common mistakes

| Mistake | Fix |
| --- | --- |
| Opening a second tab to "leave" the page | It does not hide the page. Use `__hf.away(ms)`. |
| Running probe A on localhost with no latency | Add `page.route` latency first. |
| Reading `bfcacheExercised: false` as a pass | It means not tested. Say so. |
| Calling a code-reading conclusion a finding | Act it out, or label it a hypothesis. |
| Adding a disclaimer because a standard lists one | Standards give method only. Follow the repo's copy rules. |
| Asking the user for a login | Run the `## Seed Accounts` command on the isolated instance. |
