# /dcr setup (steps 0 to 6)

Read this file once per run, before the first reviewer spawns. Do the steps under EXECUTION FLOW in order; the sections above it are what those steps use. Everything here runs inside the RISK TIER agent budget and the wave cap from `## BUDGET FIRST` in SKILL.md.

## Config Override

If this command was invoked via a local config wrapper (you see a `## Repo Config` section earlier in the prompt), use that config to accelerate review:
- **PROJECT_CONTEXT Paths** listed? → Skip step 3a context discovery scan, read those paths directly (validate with `ls` first, skip missing). Also read `REVIEW.md` and `.claude/REVIEW.md` when present, even if the list omits them. Do the same for the **Security policy** files of step 3a, and apply the rule given there.
- **Default Lens Selection** specified? → For IMPLEMENTATION/POST-IMPLEMENTATION phases: use as starting point in step 3d instead of full heuristic analysis. Still override if the actual changes clearly need an "off" lens. In `inline` mode, Security and Access Control follow MODES in SKILL.md, not this field. **For PLANNING phase: ignore this field entirely** — apply planning-appropriate lenses instead (see `## Planning Phase Lenses` if present in config, otherwise default to: Guardrails + Intent & Requirements + Logic & Edge Cases + Maintainability + Simplicity & Reuse).
- **Planning Phase Lenses** specified? → When phase is PLANNING, use these lenses instead of the defaults above, plus Guardrails and Intent & Requirements when the list omits them: every run includes those two. With either list, add Security, as its own reviewer (step 4 dispatch rule), when the plan touches a sensitive area, even when a config's planning list leaves it out.
- **Domain Wild Cards** listed? → Add to the standard wild card shuffle pool (LARGE tier, references/large-tier.md)
- **Domain Pre-Mortem Scenarios** listed? → Add to the standard pre-mortem scenario pool (LARGE tier, references/large-tier.md)
- **Sensitive Areas** listed? → Add those paths/domains to the RISK TIER sensitivity list (touching one forces LARGE)

If the config overlay date is more than 90 days old, mention: "Your `/dcr` config is over 90 days old — consider running `/jacked-setup dcr` to refresh it."

If no `## Repo Config` section is present, run all discovery steps normally.

## PHASE DETECTION

Analyze conversation signals:

**PLANNING**: Plan documents recently created/edited, architecture discussions, no code changes yet
**IMPLEMENTATION**: Active code changes in progress, functions being added/modified, work described as in-progress
**POST-IMPLEMENTATION**: User indicates completion, tests added, PR preparation, code changes appear coherent
**AMBIGUOUS**: Ask the user which phase they're in

## REVIEW LENSES

Two categories: **required** (always reviewed) and **optional** (dispatcher selects based on relevance).

### Required (always included)
| # | Lens | Focus Areas |
|---|------|-------------|
| 1 | **Guardrails** | Project conventions (from discovered context files), file sizes, naming, structure |
| 12 | **Intent & Requirements** | Does the diff do what it was SUPPOSED to do? Code-vs-intent gaps, missing requirements, NEGATIVE requirements (must-never-do, impossible states, never-exposed data), missing authorization (CWE-862), unspecified trust boundaries |

### Optional (select based on relevance to the changes)
| # | Lens | Focus Areas |
|---|------|-------------|
| 2 | **Security** | Auth bypass, injection, IDOR, data exposure, secrets, input validation |
| 3 | **Access Control** | RBAC, permissions, org/tenant isolation, cross-tenant leaks |
| 4 | **Logic & Edge Cases** | Race conditions, empty states, nulls, boundaries, error handling, concurrent edits |
| 5 | **UX & Flow** | User journey, error messages, loading states, mobile, surprising behavior; **discoverability** (are entry points present from related pages? is the path natural?); **workflow correctness** (does the change fit the user's mental model and expected flow?) |
| 6 | **Performance** | N+1, unbounded queries/loops, indexes, caching, pagination |
| 7 | **Testing** | Unit test coverage, edge case tests, regression detection, test quality, test cost (a new test that repeats an existing proof, pins the implementation, asserts that a removed thing stays removed, or is slow for what it proves) |
| 8 | **Maintainability** | Readability, coupling, magic numbers, implicit deps, code clarity |
| 9 | **Simplicity & Reuse** | Redundant logic (same thing written twice), reinvented utilities (search for existing helpers before concluding new code is needed), over-engineering (simpler structure would work equally well), premature abstraction (interface/generics for a single concrete use), dead weight (params never varied, single-use abstractions, configs for hypothetical scenarios). Do NOT flag complexity that is genuinely necessary — the question is always "can this be equally correct with less code or indirection?" |
| 10 | **Observability & Debuggability** | Error context preservation (catch blocks that destroy stack traces), silent failure detection (swallowed exceptions, missing log entries), structured logging adequacy, correlation/tracing across operations, alertability (can you set a threshold that fires before users notice?) |
| 11 | **Data Integrity & Schema Safety** | Transaction boundaries (are multi-step writes atomic?), migration rollback safety, schema-code coupling (does code assume schema state that may not exist in all environments?), cache invalidation on format changes, idempotency (safe to retry?), partial write recovery |

Phase filtering is light-touch — note the phase in each reviewer's prompt. Reviewers skip sub-areas within their assigned lenses that don't apply.

### Intent & Requirements lens (required: the half structural review misses)

Structural review plateaus at ~50-60% of bugs (NIST SATE; Charoenwet et al. ISSTA 2024). The rest are **intent violations**: structurally perfect code that does the wrong thing, including CWE-862 Missing Authorization. Every other lens reviews the code as written, so only this lens catches them. Run it in two passes:

1. **Contract discovery (read-only, write nothing yet).** Derive the intended behavior from the conversation, plan/spec/ADR files, commit messages, and CLAUDE.md/AGENTS.md. List the contracts: what each changed unit must do, its inputs/outputs, its callers, its trust boundaries.
2. **Requirement verification.** For each contract, check that the resolved diff satisfies it. Flag code that is structurally correct but does the wrong thing, drifts from the stated intent, or drops a stated requirement.

**NEGATIVE-REQUIREMENTS sub-check (every time):** write down (a) what this code must NEVER do, (b) which states must be impossible, (c) which data must never be exposed. Then verify the diff enforces each. The canonical finding: an endpoint returns the right data but never checks that the caller may see it.

## REVIEW ENGINE (configurable)

/dcr can run its reviewers on two engines. The parent dispatcher (you) ALWAYS stays in this session and keeps lens selection, finding validation, the fix phase, and the verdict — the engine only changes WHO executes the read-only reviewer briefs.

- **claude** (default): reviewers spawn as parallel Task subagents, exactly as described in SPAWNING INSTRUCTIONS and the tiered-dispatch rules.
- **codex**: reviewer briefs execute as parallel OpenAI Codex CLI jobs (the user configures the model, e.g. `gpt-6-astra`; `jacked dcr engine --json` reports the model the installed Codex CLI can actually serve). Review findings come back as schema-validated JSON files. The `keep_on_claude` lenses and the Frontend Design reviewer always stay on Claude.

### ENGINE CHECK (once per /dcr run, before Wave 1)

Skip this entire section when NOT running inside Claude Code (Codex or another runtime: there is no Task tool and you are already the review engine — review inline per the lens instructions).

Run `jacked dcr engine --json` as one fast Bash call, then branch:
- Command not found, or any `"engine"` value other than `"codex"` → use the Claude engine everywhere and do not mention engines at all (the default path, zero noise).
- Command FOUND but it exits non-zero or prints unparseable output → use the Claude engine, but announce one line: `Engine check failed ([short error]) — reviewers run on Claude.` (jacked is installed, so a broken check is signal, not noise).
- `"engine": "codex"` with `"usable": false` → announce one line: `Codex engine configured but not usable ([reason]) — reviewers run on Claude this time.` Then use the Claude engine.
- `"engine": "codex"` with `"usable": true` → use CODEX DISPATCH below for this run and add `Engine: Codex ([model], effort [effort])` to each wave announcement.

Remember `model`, `effort`, `keep_on_claude`, and `schema_path` from the JSON — CODEX DISPATCH uses all four.

### CODEX DISPATCH

When the engine check returns codex usable, Read `references/codex-engine.md` (reference path rule in BUDGET FIRST) and follow it for this run. It holds the carve-out-before-grouping rule, the `codex exec` job shape, collection, and the per-job Claude fallback. If the file cannot be found, announce `references/codex-engine.md not found — reviewers run on Claude.` and use the Claude engine.

## SCOPE RESOLUTION

Resolve a CONCRETE diff before anything else. Phase detection tells you HOW to review; this tells you WHAT. Never rely on "infer from recent conversation" alone: in a fresh or compacted session that silently reviews the wrong thing or nothing. Stop at the first match:

1. **User-specified scope** in `$ARGUMENTS` (branch, SHA, PR number, or paths): `git diff <base>...<head>`, `git show <sha>`, `gh pr diff <n>`, or scope to the named paths. A named path that is new and untracked has no diff: review the file as it is. For named paths, also run `git ls-files --others --exclude-standard -- <paths>`, so that a new file inside a named folder is in scope.
2. **Feature branch** (any branch but the default one): from the base to the working tree, so commits, staged and unstaged changes, plus untracked files. Default branch: `git remote show origin | sed -n 's/.*HEAD branch: //p'` (fall back to `main`, then `master`). Base: `git merge-base <default branch> HEAD`. Then `git diff <base>`, with no `...HEAD`, which would leave out everything uncommitted.
3. **Default branch with uncommitted work**: `git diff HEAD` (staged and unstaged), plus untracked files.
4. **Last commit**, only when the tree is clean: `git show HEAD`.

No `git diff` shows an untracked file. For rungs 2 and 3, list them with `git ls-files --others --exclude-standard :/` (without `:/` a subfolder lists only its own). Read each text file that these commands list as added code: they are part of the resolved diff, its line count and its file count.

Do not read an untracked file that looks like a secret (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `credentials*`, `secrets*`, a token or key store). Its content would go into the reviewer briefs, and a Codex job sends its brief off the machine. Name the file in the scope line as "untracked, not read" and go on.

Announce the resolved scope ("Reviewing branch X (42 files vs main, 3 of them uncommitted)", "Reviewing uncommitted changes on main (5 files, 2 untracked)", "Reviewing HEAD: <subject>"). Give the resolved diff to every reviewer (and to your own inline review) as a `## REVIEW SCOPE` section; recent conversation augments this target, it does not replace it. If the ladder yields an empty diff, say so and ask what to review.

## EXECUTION FLOW

0. **Plan mode check**: Look for a current system reminder containing "Plan mode is active" or "you MUST NOT make any edits" (exact phrases, not partial matches). **Plan mode active** → Read `references/conditional.md` § PLAN MODE and follow it: it settles the phase (PLANNING), the tier, the lenses, the review target, and the one editable file. **The arguments name a plan file as the thing to review** (a plan, spec or design doc, as in `/dcr <plan file>`), in plan mode or out of it → follow the same section with that file as the target. A plan named beside a branch, a diff or code (`/dcr check this branch against <plan file>`) is context for a code review: read it for the intent, resolve the diff, and do not edit the plan. If conditional.md cannot be found: phase = PLANNING; tier from the plan's blast radius (an architectural/multi-system plan or one touching a sensitive area is LARGE, else MEDIUM); lenses = Guardrails + Intent & Requirements + Logic & Edge Cases + Maintainability + Simplicity & Reuse unless a Repo Config sets Planning Phase Lenses, and add Security, as its own reviewer (step 4 dispatch rule), when the plan touches a sensitive area, even when a config's planning list leaves it out; review the plan file that the arguments name as the thing to review, else the one in the system reminder, and edit only that file.

Unless step 0 set a plan file as the target, resolve the diff now with SCOPE RESOLUTION above.

1. **Detect phase** using the signals above. If ambiguous, ask the user. Then **classify the RISK TIER** (see BUDGET FIRST) from the resolved diff: changed-line count, file count, and sensitive areas (grep the diff paths/hunks for auth/credential/RBAC/tenant/billing/migration/lock signals plus any repo-configured Sensitive Areas).
2. **State the scope, then announce**: derive the branch's stated scope in ONE sentence from the strongest source available (the PR title/body, the plan doc, the commit messages, the user's request; last resort, the diff itself) and set `scope = "<sentence>"`. Then: "Starting parallel DCR. Phase: [PHASE]. Tier: [TIER] — [one-line justification]. Scope: [SCOPE]. Selecting relevant lenses and spawning reviewers." The scope line travels into every reviewer prompt (SPAWNING INSTRUCTIONS item 13) and decides which findings this PR must fix (FIX PHASE step 10).
3. **Initialize** the run state that SKILL.md lists under step 3.
   - LARGE tier only: Read references/large-tier.md and shuffle its persona and wild card pools

### PRE-WAVE CONTEXT DISCOVERY

Before spawning Wave 1, discover project context that ALL reviewers need.

3a. **Scan for project convention and design files.** Use Glob/Read to check for:

    - **Agent instructions:** `CLAUDE.md`, `.claude/CLAUDE.md`, `**/CLAUDE.md`, `AGENTS.md`, `.cursorrules`, `.cursor/rules/*.mdc`, `.github/copilot-instructions.md`, `.windsurfrules`
    - **Review instructions:** `REVIEW.md`, `.claude/REVIEW.md` (the code owners' notes on what a reviewer must care about in this repo: what failure looks like, paths to skip, limits on nits)
    - **Security policy:** `SECURITY.md`, `.github/SECURITY.md`, `docs/SECURITY.md`. When the file exists, tell the Security and Access Control reviewers to judge each finding against it as in scope, out of scope or not covered, instead of guessing the threat model.
    - **Guardrails and conventions:** `*GUARDRAILS*`, `*guardrails*`, `CONTRIBUTING.md`, `STYLE_GUIDE.md`, `CODING_STANDARDS.md`, `.editorconfig`, `biome.json`, `.eslintrc*`, `.prettierrc*`, `ruff.toml`
    - **Design docs and decisions:** `docs/`, `design/`, `doc/`, `architecture/` (both `*.md` and `*.html`; jacked plans are HTML), `adr/`, `adrs/`, `decisions/`, `architecture-decisions/`, `docs/plans/`, `docs/superpowers/plans/`, and root-level `RFC*`, `DESIGN*`, `ARCHITECTURE*` (`.md` or `.html`)

    Read everything found: skim large directories, but fully read root-level convention files and any design docs related to the code under review. Combine them into a `PROJECT_CONTEXT` block for the reviewer prompts.

3b. **Detect frontend changes:**
    - A change is frontend-meaningful when the diff touches how the UI LOOKS or is structured,
      not merely a file with a frontend extension:
      - Any `*.css`, `*.scss`, `*.vue`, `*.svelte`, or UI-template `*.html` file → yes
      - `*.js`, `*.jsx`, `*.ts`, `*.tsx` → yes ONLY if the diff hunks touch markup/JSX/templates,
        class names/styles, DOM structure, or animation/motion code. A pure logic change in a
        `.js` file (data handling, API calls, state math) is NOT a frontend change.
    - If a frontend-meaningful change is present AND any frontend-design related skill is listed
      in the available skills, set `frontend_review = true`

3c. **Announce context found:**
    ```
    **Context discovered:**
    - Guardrails: [filename] ([N] lines) / none found
    - Agent instructions: [filenames found] / none found
    - Review instructions: [REVIEW.md, .claude/REVIEW.md if found] / none found
    - Design docs: [filenames found] / none found
    - ADRs: [filenames found] / none found
    - Frontend review: Yes ([N] frontend files changed, [skill] available) / No
    ```

### LENS SELECTION

3d. **Select lenses for this review.** Guardrails and Intent & Requirements are always included. For the remaining 10,
    choose those that are genuinely relevant to the phase and specific changes under review.

    **Selection criteria:**
    - Code type: API routes → Security + Access Control; UI code → UX & Flow; data logic → Logic & Edge Cases; queries → Performance.
    - Phase: Planning → Testing judges testability; Post-implementation → Testing checks actual coverage.
    - Project context: multi-tenant → Access Control; pure CLI tool → probably skip UX & Flow.
    - A UI element added, moved, renamed, or hidden, or any user-visible behavior change → UX & Flow (discoverability emphasis).
    - New code or substantial refactoring → Simplicity & Reuse (pairs with Maintainability).
    - Error handling, async/background work, external calls, multi-step workflows → Observability & Debuggability.
    - Migrations, multi-table writes, cache read/write, serialization, enum/type changes → Data Integrity & Schema Safety.
    - When in doubt, include the lens.

    **Bounds**: Guardrails + Intent & Requirements + at least 3 optional lenses (5 total minimum). Maximum is all 12.
    Reviewer COUNT comes from the RISK TIER, not the lens count: SMALL runs every selected lens
    in one consolidated reviewer; MEDIUM splits them across 2; LARGE pairs them (2 per reviewer,
    up to 6 reviewers, 7 when Security runs alone). Lens selection decides WHAT gets reviewed; the tier decides HOW WIDE.
    Remember: selecting Security or Access Control makes the tier LARGE.

### SPECIALIST LENS DISCOVERY

3d-ii. **Specialist lenses.** Glob `~/.claude/lenses/*.md` and `.claude/lenses/*.md`. If neither directory exists, skip (lenses are optional). **Either directory exists** → Read `references/conditional.md` § SPECIALIST LENS DISCOVERY and follow it; matched lenses stay inside the RISK TIER's specialist cap (SMALL: 2, MEDIUM: 3, LARGE: 4).

3d-iii. **Engine check.** Run the ENGINE CHECK from the REVIEW ENGINE section (one `jacked dcr engine --json` Bash call; skip when not running inside Claude Code). Its result decides whether this run's non-carve-out reviewers spawn as Task subagents or as Codex CLI jobs. The check runs once and applies to EVERY wave in this run, re-check waves included.

3e. **Announce selected lenses with reasoning:**
    ```
    **Lenses selected ([N] of 12):**
      ✓ Guardrails (always)
      ✓ Intent & Requirements (always)
      ✓ Logic & Edge Cases — new conditional branching in the parser
      ⊘ UX & Flow — no frontend or user-facing changes
      ... (one line per lens, ✓ or ⊘ with the reason)
    **Specialist lenses:**
      ✓ Accessibility (specialist) — frontend files changed
    ```

### DIAGNOSTIC PRE-GATE (IMPLEMENTATION and POST-IMPLEMENTATION — runs BEFORE Wave 1)

3f. In both implementation phases, gather deterministic ground truth BEFORE spawning any reviewer, so no reviewer burns tokens rediscovering type/import/test breakage:

- **Detect the toolchain** from the repo (e.g. ruff/flake8/mypy/pyright for Python; eslint/tsc/biome for JS/TS — honor the config files found in step 3a) and the test runner. **Honor project CLAUDE.md rules for HOW to invoke them** (e.g. `uv run python -m pytest`, never bare `python -m pytest`). Take the commands from CI (`.github/workflows/*.yml`), the `Makefile`, `package.json` scripts or the project instructions; never invent them. Include the compile or type-check step where the stack has one (`tsc --noEmit`, `mypy`, `cargo check`, `go build ./...`).
- **Run** the linter + type-checker on the CHANGED files and run the relevant/affected tests (targeted, seconds). Capture pass/fail and the concrete error output. The FULL suite runs once, on a frozen tree, as the final gate of the goal or batch after the last fix wave, never after every micro-fix and never per milestone of a multi-milestone run (a /dcr inside a goal runs targeted tests only; the goal's one full suite comes at the very end). At the end of a goal or batch, run this review beside that one gate over the same combined tree, not before it; a review fix that changes code costs one re-gate.
- **Gate**: if anything fails, FIX the mechanical failures yourself NOW (you, the parent) and re-run until green — do not spawn reviewers onto a tree that lint or tests already condemn. A failure you cannot fix mechanically (genuine design question) goes to the user before any wave spawns.
- **Inject** the (now green) results as a `## DETERMINISTIC DIAGNOSTICS — ground truth` block into every reviewer's prompt (alongside PROJECT_CONTEXT).
- **Skip gracefully** if no toolchain/test runner is detected, or the project can't be built/run in this environment: note "Diagnostics: no toolchain detected — skipped" and proceed with the LLM lenses only. Do NOT fabricate diagnostics.

This runs once, before Wave 1 — it does NOT re-run per wave (the FIX PHASE re-runs the relevant tools after applying fixes).

### WAVE 1 — Selected Coverage

4. **Group** the selected lenses per the RISK TIER:
   - **SMALL**: ONE consolidated reviewer carries every selected lens. No persona, no wild card.
   - **MEDIUM**: TWO reviewers, lenses split evenly by affinity (e.g. correctness-ish lenses together, structure-ish lenses together). No personas, no wild cards.
   - **LARGE**: pair the lenses — each reviewer gets exactly 2 (odd count: one reviewer gets a single lens and goes deeper). Number of reviewers = ceil(selected_lenses / 2), range 3-6, or 7 when Security runs alone.
   - **Model of each spawn:** the tiered-dispatch rule that SKILL.md lists under step 4.
5. **Assign** (LARGE tier only) each reviewer a unique persona and unique wild card from references/large-tier.md. SMALL/MEDIUM reviewers get neither.
6. **Announce**:
   ```
   **Wave 1 [TIER] — [N] lenses across [M] reviewer(s)**
   - Reviewer A: [Lens X] + [Lens Y]
   - Reviewer B: [Lens Z] + [Lens W]
   ```
   (SMALL example: `**Wave 1 SMALL — 5 lenses, 1 consolidated reviewer** - Reviewer A: Guardrails + Intent & Requirements + Logic & Edge Cases + Testing + Simplicity & Reuse`. The LARGE format, with personas, wild cards, and the pre-mortem analyst, is in references/large-tier.md.)

#### CONDITIONAL reviewers and prompt blocks

Each condition below triggers ONE read of `references/conditional.md`; skip the read when the condition is false.
- **`frontend_review = true`** (step 3b) → Read § FRONTEND DESIGN REVIEWER. It adds one dedicated Wave-1 reviewer in the SAME message (any tier; explicit `model: "fable"` on a Fable-class session; counts against the agent budget; one-shot, no re-check).
- **UX & Flow lens selected** → Read § UX & FLOW DISCOVERABILITY SUB-CHECKLIST and append it to that reviewer's Lens details (item 3).
- **Security lens selected** → Read § SECURITY LENS DEFENSIVE FRAMING and prepend it verbatim to that reviewer's spawn prompt.
