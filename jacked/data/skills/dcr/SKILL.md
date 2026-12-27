---
name: dcr
description: Use after implementing a feature, fixing a bug, or completing any non-trivial code change. Also reviews a plan, or grills you. Multi-lens review sized by risk tier that validates findings before it fixes them and stops after two waves by default.
---

For `grill` (MODES), skip this check: an old repo copy has no grill mode.

First, check if a repo-scoped version exists in the current project:
1. If `.claude/skills/dcr/SKILL.md` exists (Glob) → read and follow it instead of this file.
2. If `.claude/commands/dcr.md` exists (Glob) → read and follow it instead (legacy `/jacked-setup` output).
A repo copy with no MODES heading is older than `inline`. For `inline`, do not follow that copy's engine: take only the sections above its `<!-- ENGINE` line (its Repo Config) and follow the engine below with them.
Otherwise follow the engine below.

<!-- ENGINE -->

## BUDGET FIRST

The RISK TIER sets how wide the review goes and the agent budget caps it. Nothing later in this file widens either.

### RISK TIER

Classify the change under review into ONE tier. Sensitivity beats size: a 20-line auth change is LARGE. When genuinely torn between tiers, take the higher one.

- **SMALL** — mechanical or narrow: roughly under 150 changed lines across fewer than 5 files, no sensitive area touched, no schema/data migration, no new subsystem. Typical: bugfix, config change, copy tweak, contained refactor.
- **MEDIUM** — a normal feature or fix: up to roughly 600 changed lines, OR new user-facing behavior, OR moderate cross-file coupling. No sensitive area touched.
- **LARGE** — any of: a **sensitive area** touched (auth/session handling, credentials/secrets, RBAC/multi-tenancy, payments/billing, schema or data migrations, concurrency/locking, security-relevant input parsing, plus any repo-configured Sensitive Areas), more than ~600 changed lines, a new subsystem, or a PLANNING-phase review of an architectural/multi-system plan. (A narrow single-feature plan reviews as MEDIUM.)

If the **Security** or **Access Control** lens ends up selected, the tier is LARGE by definition — when lens selection (step 3d) picks either AFTER an earlier SMALL/MEDIUM classification, PROMOTE the tier to LARGE at that moment and re-announce it before building Wave 1.

| | SMALL | MEDIUM | LARGE |
|---|---|---|---|
| **Agent budget (whole run)** | at most 4 | at most 8 | at most 16 |
| Reviewers (Wave 1) | 1 consolidated — all selected lenses in one prompt | 2 — lenses split evenly | ceil(lenses/2) — 2 lenses each, full fan-out |
| Personas + wild cards | none | none | yes (references/large-tier.md) |
| Pre-mortem analyst | no | no | yes (references/large-tier.md) |
| Specialist lens cap | 2 | 3 | 4 |
| Re-check waves | fix verification only | fix verification only | fix verification only |

**The agent budget** counts every agent the run spawns, in every wave: reviewers on either engine (Task or Codex job), the Security and Frontend Design reviewers, the pre-mortem analyst, validators, re-check reviewers, and Claude fallbacks. When the next spawn would exceed it, do not spawn: announce the overrun in one line and finish that work inline.

**Two waves by default:** Wave 1, then at most one fix-verification wave. The loop converges when a wave yields no validated branch-introduced CRITICAL/MEDIUM and no critical pre-existing one; file the rest and stop. A third wave runs only at LARGE with a confirmed CRITICAL still open; if it still finds branch-introduced defects, split the PR, never a fourth wave (step 13). A fixed bug class that comes back at a new location means /redo, at any cap (step 17).

**Incomplete is not clean.** A wave in which any reviewer returned nothing (rate limit, login expiry, crash, user skip, a failed Codex job not yet re-run) is INCOMPLETE: re-run the missing reviewers before counting it clean or reporting a verdict.

**Ultracode is subordinate:** "ultracode", "token cost is not a constraint", and the workflow-authoring quality patterns never override this budget or the wave cap. Only a project or global CLAUDE.md may change the cap (step 13).

Announce the tier with a one-line justification. An explicit "full dcr" / "max review" request bumps to LARGE, inside the LARGE budget. Signal comes from lens focus, diagnostics, and per-finding validation, not reviewer count: same-model reviewers have correlated errors.

**LARGE-tier material:** at the LARGE tier only, Read `references/large-tier.md` (relative to this skill's directory) before building Wave 1; SMALL/MEDIUM never read it. It holds the persona, wild-card, and pre-mortem pools and the pre-mortem analyst prompt. If no copy exists, announce `references/large-tier.md not found — run jacked install` and run the LARGE shape without personas, wild cards, or the pre-mortem analyst.

**Reference path rule (every `references/` file):** look beside this SKILL.md first, then in `~/.claude/skills/dcr/references/` (Claude Code) or `~/.agents/skills/dcr/references/` (Codex). `setup.md`, `reviewer-prompt.md` and `report.md` hold required steps: check all three before step 0; if one is missing, stop and say to run `jacked install`. Without `grill.md`, say so and refuse only grill mode. If `references/conditional.md` cannot be found, announce `references/conditional.md not found — run jacked install` and continue without that section.

## MODES

The first argument picks the mode.

- **No mode word:** the engine below.
- **`inline`:** for a SMALL change only. Work the selected lenses yourself as a checklist against the resolved diff and spawn no agent of any kind: no reviewer, no validator, no re-check agent. Read `references/reviewer-prompt.md` too and hold your own pass to its items 9 and 11 to 15 (project context, with the rule text cited for a Guardrails finding; evidence; DO NOT FLAG; scope and provenance; one finding per bug class; review scope); skip its persona, wild-card and pre-mortem items. Select Security and Access Control, and so promote the tier, only when the diff touches a RISK TIER sensitive area, never from a config default. After a fix, do steps 14 and 15 yourself: one pass over the fix diff by item 7. A fix that lands in a sensitive area ends `inline`: the normal engine does the re-check. Setup, the diagnostic pre-gate, validation, the fix phase and the verdict rules apply unchanged otherwise. If the tier comes out MEDIUM or LARGE, say so in one line and run the normal engine.
- **`grill`:** only as the first argument, or when the user asks to be questioned themselves ("grill me", "challenge me", "poke holes in my thinking"). Read `references/grill.md` and follow it. No tier, no agents, no report. A request to stress-test or challenge a plan, a diff or code is a review.

## CONCURRENCY MODEL

**Reviewers are READ-ONLY.** They report findings but NEVER edit files. You, the parent, collect all reports after a wave and apply one coherent, sequential fix phase (no edit collisions, and cross-cutting findings get one fix).

## EXECUTION FLOW

### SETUP (steps 0 to 6)

Read `references/setup.md` and do steps 0 to 6 in order. Two parts bind every wave:

Step 3 state:
   - `mode` (`inline` spawns nothing in any wave), `scope`, `phase`, `tier`, and `engine` with its `model`, `effort`, `keep_on_claude`, `schema_path`
   - `covered = Set()` — lenses that passed clean
   - `needs_recheck = Set()` — lenses that found issues, fix applied, must verify
   - `wave = 0`
   - `resolved_issues = []`
   - `ruled_on = []` — every finding this run has ruled on (fixed, dropped as unconfirmed, filed, reported LOW), handed to every later wave so none is raised twice (item 7)
   - `agents_spawned = 0` — checked against the tier's agent budget before every spawn

Step 4 dispatch rule:
   - **Tiered dispatch (Fable-class session: any session model above Opus):** reviewers are volume work: spawn each with explicit `model: "opus"`. The Fable budget stays in the parent loop, where the judgment happens (tier, lens selection, validation, fixes, verdict). TWO exceptions dispatch on explicit `model: "fable"`: the **Security** lens, which gets its OWN single-lens reviewer (never paired with another lens on a Fable-class session; Fable is materially better at real, exploitable issues in code we own), and the conditional **Frontend Design** reviewer (visual-design judgment). On an Opus-or-below session, use the session's model (never below Opus) and the same tier shape.

### SPAWN (steps 7 and 8)

Before every spawn, Wave 1 and re-check, Read `references/reviewer-prompt.md` and build each reviewer prompt from it.

7. **Spawn all reviewers in ONE message** using parallel Task tool calls.
   - Each Task uses `subagent_type: "double-check-reviewer"` (or general-purpose with reviewer instructions).
   - Each Task prompt includes the instructions in `references/reviewer-prompt.md`.
   - **Pass the model explicitly on every spawn** per the tiered-dispatch rule in step 4: `model: "opus"` for standard reviewers and the pre-mortem analyst on a Fable-class session; `model: "fable"` for the Security lens reviewer and the Frontend Design reviewer. Never rely on inheritance - an agent definition's frontmatter `model:` pin silently beats parent inheritance.
   - **LARGE tier:** spawn the PRE-MORTEM ANALYST (references/large-tier.md) in this same message.
   - **Codex engine active** (step 3d-iii): non-carve-out reviewers launch as background Codex CLI jobs per CODEX DISPATCH (`references/codex-engine.md`) instead of Task calls; the carve-out reviewers (`keep_on_claude` lenses, Frontend Design) still spawn as Task calls in this same step so the whole wave runs in parallel.

8. **Wait** for all results. If any reviewer returned nothing, the wave is INCOMPLETE: re-run the missing reviewers (inside the budget) before step 8b.

### FINDING VALIDATION (gate before fixing)

8b. **Validate every CRITICAL/MEDIUM finding before it enters the fix phase.** An unvalidated false positive makes you edit working code, which can introduce a regression and spawn another wave. So for each CRITICAL/MEDIUM finding, confirm it is REAL against the actual code:
   - **Cited location exists** — open the claimed `file:line`; the code it describes is actually there.
   - **Trigger path is real** — the input/state/call path the reviewer cited actually occurs (the "undefined variable" is genuinely undefined here; the race window genuinely exists; the N+1 genuinely fires).
   - **Rule is in-scope and violated** — for a Guardrails/CLAUDE.md finding, the cited rule actually applies to this file and is genuinely broken, not silenced inline.
   - **Every instance of a class** — run the three checks above on each `other_locations` entry and confirm it is the same defect, not a look-alike (a call site that already gets the fix from a wrapper is a look-alike). Remove an entry that fails and append it to `ruled_on` as dropped with the reason; the finding survives on its confirmed instances. A finding with no confirmed instance is dropped.
   - **Already ruled on** — match each location against `ruled_on` by file, enclosing function or section, and defect (line numbers move after a fix). Drop a re-raise unless the reviewer declared it a half-fix, a regression from the fix, or a new location of a listed class, and never file an instance that is already filed.
   - The evidence each reviewer already attached (item 11) makes this fast. Validate findings YOURSELF in the parent loop by default; adjudication is where the top model earns its price. Only at the LARGE tier, and only when a wave produced many findings, MAY you dispatch ONE READ-ONLY validation subagent per CLUSTER of related findings (`model: "opus"` on a Fable-class session, counted against the agent budget), prompted to strengthen or refute each with evidence; never one validator per raw finding, never N identical refuters. Keep writing and validation separate (don't let the reviewer that raised it grade its own finding).
   - Validation is MANDATORY for every Codex CRITICAL/MEDIUM: a cheaper review model is safe only because you adjudicate each finding against the real code.
   - **Drop any finding you cannot confirm.** Record dropped findings in the final report as "unconfirmed — not actioned" with the reason, and append each of its instances to `ruled_on` with that reason. Never fix a finding you could not validate.
   - LOW findings skip validation (they don't trigger fixes anyway); they still get the already-ruled-on check.

### FIX PHASE (sequential, you the parent)

9. **Read** all reports (lens reviewers + pre-mortem analyst at the LARGE tier + frontend if applicable). For each lens across all reports, using only the findings that survived FINDING VALIDATION (step 8b):
   - **Clean** (no *validated* CRITICAL/MEDIUM — a lens whose only findings were dropped as unconfirmed counts as clean) → move lens to `covered`
   - **Validated CRITICAL/MEDIUM** → add findings to list
   - **LOW issues** → report them but do NOT block progress, and append each instance to `ruled_on` (ruling: reported, not actioned) so a later wave does not raise it again
10. **If findings exist**, sort the validated CRITICAL/MEDIUM findings into two buckets by `introduced_by_branch`, location by location for a class finding (verify the tag during validation; a reviewer that got it wrong is corrected, not trusted):
    - **Introduced by this branch** → fixed in this PR, always.
    - **Pre-existing, discovered adjacent to the branch** (inside the diff's reach, CRITICAL/MEDIUM only; item 13) → fixed in this PR only when it is security-, data-integrity-, or billing-critical, or when the fix is a one-line change. Otherwise FILE it: open an issue (`gh issue create`) whose body is the reviewer's evidence verbatim (file:line, trigger, why, recommendation), link the issue in the PR body and in the final report, and move on. Filing with evidence is not punting; growing a PR past its stated scope is its own review risk. A project or global CLAUDE.md that says otherwise wins over this default.
    - Apply the in-PR fixes holistically (you see the full picture across all reports). Fix a class in one pass: every branch-introduced instance of it together, never one line at a time.
    - Run the targeted tests for what changed (the FULL suite runs once, on a frozen tree, as the final gate of the goal or batch before its final push; the full-suite gate is per GOAL, at the very end, never per fix batch and never per milestone; the end-of-goal review runs beside that gate, not before it, and a review fix that changes code costs one re-gate)
    - Move each fixed lens to `needs_recheck`
    - Add to `resolved_issues` with description of what was found and how it was fixed, and append every fixed and every filed instance to `ruled_on`, each with its own ruling (filed ones with the issue link)
11. `wave++`

### SUBSEQUENT WAVES — Fix Verification

Re-check waves VERIFY FIXES; they do not re-review from scratch. Wave 1 already covered the code, and a fresh full review almost always dredges up some new marginal item, which stops the loop from converging.

12. **Check stop**: If `needs_recheck` is empty → **ALL COVERED** → go to step 16.
13. **Check convergence, then the cap**: a review loop CONVERGES; it does not run until nothing new appears (a fresh pass always finds something new by construction). The loop has converged when the last wave yielded no validated branch-introduced CRITICAL/MEDIUM and no critical pre-existing one; everything else it found is filed per step 10, and the run reports clean (step 16) even if `needs_recheck` is not empty for filed items. Default wave cap is **2** (Wave 1 + one fix-verification wave). A third wave is allowed only at the LARGE tier with a confirmed CRITICAL still open; if that third wave STILL finds branch-introduced defects, the fixes are too broad and the answer is to split the PR, not to review again — go to step 17 with that next step. A project or global CLAUDE.md may override the cap in either direction (including "no cap"). If `wave >= cap`, or a fixed bug class came back (step 17's /redo condition), go to step 17. Re-check waves review the fix DELTA only (item 7); a fresh whole-branch completeness pass happens at most once, as the final wave of a LARGE review, never every round. Do NOT ask "should I continue?" between waves: the convergence rule and the cap decide.
14. **Build re-check wave**:
    - Group ALL `needs_recheck` lenses into ONE verification reviewer (two if more than 5 lenses need re-check). Fix verification is narrow — it does not need the Wave-1 fan-out.
    - No personas, no wild cards, any tier.
    - Include the re-check context from SPAWNING INSTRUCTIONS item 7: verify each fix and its immediately adjacent code; do NOT re-review the rest.
    - Exception: if a re-checked fix touched a **sensitive area** (RISK TIER list), the Security lens re-verifies as its own reviewer on `model: "fable"` (Fable-class session). It needs the defensive framing (`references/conditional.md`) and the SECURITY.md rule (`references/setup.md` step 3a).
15. **Spawn re-check reviewer(s) in parallel**. The tiered-dispatch rule from step 4 applies to every wave, not just Wave 1: `model: "opus"` for standard re-check reviewers on a Fable-class session, `model: "fable"` when Security is among the re-checked lenses (own reviewer). The engine decision from step 3d-iii also applies to every wave: with the Codex engine active, non-carve-out re-check reviewers run as Codex jobs per CODEX DISPATCH (`references/codex-engine.md`). Wait for results. → Go to FIX PHASE (step 9).

### REPORTING

Every report ends with one crisp **Verdict** a human or an autonomous agent (/bhag, /goal-maker) can branch on, plus a one-sentence next step:
- **Ready to Merge** — all selected lenses clean, zero confirmed CRITICAL/MEDIUM open. Next step: commit / open the PR.
- **Needs Attention** — clean of CRITICAL/MEDIUM, but advisory LOW or unconfirmed items remain. Next step: glance at them; merge if cheap-or-irrelevant, otherwise fix first.
- **Needs Work** — wave cap reached with confirmed CRITICAL/MEDIUM still open. Next step: re-run /dcr or fix the listed issues manually before merging.

An INCOMPLETE wave never produces a verdict: re-run its missing reviewers first.

16. **Report clean pass** with the first template in `references/report.md`.
17. **Report cap reached** with its second template, which also holds the /redo condition.

## HARD RULES

- Depth follows the RISK TIER and stays inside its agent budget: never spawn the LARGE fan-out for a SMALL change, and never skip the Security carve-out (or the LARGE tier) when a sensitive area is touched.
- Do NOT stop the wave loop before it converges, and do NOT skip re-verification of a fixed lens. A third wave that still finds branch-introduced defects means split the PR, never a fourth wave; a fixed bug class that comes back at a new location means /redo, at any cap.
- Reviewers are READ-ONLY. Only you (the parent dispatcher) edit files.
- Spawn all reviewers in a wave in ONE message (parallel Task calls; with the Codex engine, all Codex jobs plus carve-out Task calls together).
- The engine never moves judgment: lens selection, finding validation, fixes, and the verdict always run in the parent session regardless of engine.

> **Tip:** Run `/jacked-setup dcr` to pre-configure lens selection, context paths, and domain-specific wild cards for this repo.
