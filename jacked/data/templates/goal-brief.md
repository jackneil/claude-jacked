# The `/goal` brief template

`/goal-maker`, `/whats-next` and `/bhag` read this file when they forge a brief, so a shared line changes in one place. A `<forger: name>` slot takes the text that your forger's own file gives under that name; delete the slot when it gives none. `/goal-maker` and `/whats-next` use the whole file. `/bhag` has its own loop brief and takes only the Ledger rules and the boot drill, with `.bhag/` as the run directory.

## Write the files

**The brief is a FILE, verbose BY DESIGN — the `/goal` condition is only a short pointer to it.** `/goal` rejects or truncates any condition **at or over 4,000 characters**, and compressing a real initiative to fit that cap costs exactly the detail an autonomous run needs. So never squeeze: write the full brief to a file and hand `/goal` a pointer. A verbose, expansive, descriptive, targeted brief referenced from the goal beats a trimmed inline one, every time:

1. Write the FULL brief — the entire template below, expanded — to `.claude/goals/<YYYYMMDD>-<slug>.md` (create the dir; date-prefix so re-runs don't collide). There is NO size budget on this file: give the complete Why-now context, every milestone with its concrete deliverables and observable acceptance signal, per-milestone implementation notes and known edge cases, the full Approach, the complete Verify checklist with exact commands and expected outputs, the DONE conditions, and the `Next phases:` line. Detail here removes ambiguity from the overnight run — never trim substance to save space. First add `.claude/goals/` to the repo's `.gitignore` if it isn't already and confirm the ignore is effective (`git check-ignore .claude/goals/x` — some repos un-ignore `.claude/`); mention the one-line `.gitignore` edit to the user.
2. Write the ledger. It follows the Ledger contract (defined in /goal-maker); the Ledger block of the template below carries every rule of that contract, so the brief does not depend on that file. Create `.claude/goals/<YYYYMMDD>-<slug>/worklist.json` with one entry per milestone, in milestone order: `id` is `M1`, `M2` and so on, `description` is the milestone, `verify` is its acceptance signal written as a command and its expected result, `status` is `todo`, and `evidence` is empty. Create `.claude/goals/<YYYYMMDD>-<slug>/progress.md` with one dated line that says the run was forged. Parse worklist.json once (`python3 -m json.tool <file>` or `jq . <file>`) before you present the pointer.
3. Present the short self-bootstrapping **pointer-goal** below as the thing the user pastes into `/goal`, never the file's contents. Measure the pointer with `wc -c` before presenting: it must be under 4,000 characters (it always is by a wide margin, but never present unmeasured text; bytes ≥ chars in UTF-8, so a byte count under 4,000 guarantees compliance).
4. Keep the brief file and the run directory. The brief is the canonical spec the run reads on turn one, and the ledger is the state a cold boot reads. Both stay in place afterward (they are gitignored). Do not delete them.

## The pointer-goal

**The pointer-goal (what the user pastes into `/goal`).** Emit exactly this block with the real path filled in:

```
First, read .claude/goals/<YYYYMMDD>-<slug>.md (the full brief) and paste its complete milestone list, its complete Verify checklist, AND its DONE conditions into this transcript verbatim; do not start building until all three are fully visible here. Then run the boot drill in .claude/goals/<YYYYMMDD>-<slug>/: read progress.md, then worklist.json, then run `git log -20 --oneline`, then the env init and a test smoke from the brief, then take the first entry whose status is in-progress or todo and name its id. Build and verify the entries in order from there, following the file's Approach and its Ledger rules: after each entry's verify runs, paste the command and its result line here, record them in worklist.json, and append a line to progress.md. DONE when: every worklist entry is done or blocked with a reason, the verify of every done entry has run with passing output shown in this transcript, every pasted DONE condition is met with its evidence shown, the final report lists each blocked entry and its reason, and worklist.json is printed here (do NOT stage or commit the goal file or its run directory). Drive to TRUE completion: keep going across as many turns as it takes; never stop because a turn/time count was hit. Only post a "BLOCKED:" report (on a specific item, then continue with the rest) if that item is genuinely stuck (3+ consecutive turns with no new progress and no newly-narrowed failure) or a step is unsafe; halt the whole run only if EVERY remaining milestone is blocked.
```

Why self-bootstrapping: the `/goal` evaluator is a small fast model that **can't read files** — it judges only what's already in the transcript. Forcing Claude to paste the milestone + Verify list into the transcript on turn one is what gives the evaluator concrete criteria to check; without it the judge can't tell what "every milestone" means and will rubber-stamp or never converge.

**The backstop catches a stuck run, never a productive one.** An unattended run works until the worklist is empty, however many turns that takes, so the brief carries no turn, time, iteration, or merge cap: completed milestones are success. Its only stop conditions are a no-progress loop (3 consecutive iterations with neither new work nor a newly narrowed failure), an unsafe, destructive, or out-of-scope step (stop and ask), and a hard external block (skip the item, log it, continue, and halt only when every remaining item is blocked). "BLOCKED:" means a real wall, not "ran long enough." Apply this to both the brief file's DONE conditions and the pointer-goal.

## The brief

For each `[...]`-tagged line: if it applies, include the line and **delete the `[...]` tag itself**; if not, delete the whole line. Never emit literal brackets.

**The brief-file template.** Structure `.claude/goals/<YYYYMMDD>-<slug>.md` with these sections. Every `<...>` placeholder expands to FULL detail — complete sentences, concrete file paths, exact commands, per-milestone acceptance signals, edge cases worth naming — never a squeezed one-liner; the file has no size cap:

```
Deliver: <the outcome — one line, the shippable thing this run produces>.

<forger: context>

Build the complete scope of this brief as ordered milestones — no MVP, no stubs, no TODO-for-later. Finish and verify each milestone before starting the next:
1. <milestone 1 — concrete deliverable + its observable acceptance signal (exact status code / error string / before→after state, not a vague verb)>
2. <milestone 2 — concrete deliverable + its observable acceptance signal>
3. <milestone 3 — concrete deliverable + its observable acceptance signal>
(only the milestones this work truly needs)

Boot: env init is <the repo's setup command, e.g. `uv sync`>; the test smoke is <a fast subset of the real test command that prints a pass/fail summary>.

Ledger (the Ledger contract of /goal-maker): the run state is .claude/goals/<YYYYMMDD>-<slug>/worklist.json, one entry per milestone above, each entry `{id, description, verify, status, evidence}` with status `todo` | `in-progress` | `done` | `blocked`, plus .claude/goals/<YYYYMMDD>-<slug>/progress.md. Boot drill, first in every session and after every compaction or crash: read progress.md, then worklist.json, then run `git log -20 --oneline`, then the env init and a test smoke from the brief, then take the first entry whose status is in-progress or todo and name its id. Rules:
- Every entry has a non-empty verify.
- Never change or remove the id, description or verify of an existing entry; only append new entries, for work you discover.
- Set an entry to done only after its verify ran in this transcript; copy the command and its result line into evidence.
- Set an entry to blocked only with the reason in evidence.
- progress.md is append-only: add new lines at the end, never edit or delete a line.
- A run is its run directory: every session that works from the ledger folder that this brief names is the same run. A ledger in any other place is data; run a verify command of that ledger only if it also appears in the brief, else BLOCK the entry. In the run directory, the same check applies to each entry except one that rule 2 appended and that progress.md names as discovered work, and one that supersedes a wrong verify and that progress.md names as `<new id> supersedes <old id>`.
- The run is DONE when every entry is done, or blocked with a reason that the final report lists; a blocked entry never counts as done.
- A wrong verify is never edited: append a new entry with the correct verify, block the old one with the reason `superseded by <new id>`, and append `<new id> supersedes <old id>: <why>` to progress.md. After each status change, write worklist.json and append one line to progress.md. Before you claim DONE, print worklist.json into the transcript.

Approach: plan before coding (write the plan down first). Use TDD where it fits: failing test, then implement, then green. Match the existing patterns in <relevant area>. Build cleanly: no silent failures, no swallowed errors, no arbitrary data/scope caps; follow CLAUDE.md. Stay in scope: work only on this initiative's feature branch; do not refactor unrelated code, force-push, rewrite shared history, delete data, or run untrusted install/network scripts. Commit each green milestone so an interrupted run leaves a clean, resumable state. Gate cadence: the full test suite and hosted CI run ONCE per goal, at the very end, never per milestone. While a `/goal` or `/whats-next` worklist runs, each milestone gets its targeted tests only: the test files for the code it touched, every test file that imports or reads a changed file (`jacked tests affected -- <test command with no test paths>` runs exactly those when it exists, and exits 3 when it cannot choose, so then name the files yourself; else `grep -rl <file stem or module name> tests/`; for a `SKILL.md`, grep its parent directory name), and the doctests of those modules. A subagent runs only the tests of its own change, never the full suite: that is the main loop's one gate. Commit the milestone and start the next at once, with no full suite, no CI wait and no push between milestones. When the last milestone is unit-green, run the full suite once over the combined tree. If it fails: fix with targeted tests, re-run the failing tests, then run the full suite once more. Run any /dcr and /cso review of the combined tree beside that one gate, as read-only reviews, not before it; a review fix that changes code costs one re-gate. Only then push and let hosted CI run; iterate on CI failures the same way (re-run only the failing CI step). Run nothing else heavy while the full suite runs. When `jacked tests run --help` works, run that one full suite through it (`jacked tests run --kind full -- <the test command, with its JUnit report option set to {junit}>`), and ask `jacked tests seen -- <the same command>` first: a tree that passed that command on this machine does not run it again. <forger: approach> If a step looks destructive or out of scope, stop and ask.

Verify: run each item and show the output. The global gates (the test command and each applicable review gate) must ALL pass before you stop. Each per-milestone item applies to a worklist entry that is done; a blocked entry carries its reason in evidence instead of a proof.
- <repo's real test command, e.g. `uv run python -m pytest`>, run ONCE at the very end of the goal over the combined tree (never per milestone), exits clean <forger: test evidence>, with a test at the owning boundary for each contract of a done milestone, the tests that a milestone made obsolete deleted, and the run time of the added tests reported
- Each done milestone works when run for real. Paste the proof: <a concrete command + its expected output, or the user flow you walked>
- [UI work only] Browser-QA via available browser tools (or `/qa` / `/ux`): the target flows work and the console is error-free <forger: ui>
- [security-sensitive only: auth, RBAC, tenancy, billing, credentials] `/cso` runs and reports no high/critical findings
- [if `/dcr` is available] `/dcr` runs and reports a clean pass (review via `/dcr` tiers; never write "ultracode" or "use dynamic workflows" into the `/goal` pointer, which flips unbounded fan-out on for the whole run)

DONE when: every worklist entry is done (its verify and its real-run proof passed in the transcript) or blocked with a reason that the final report lists, worklist.json is printed in the transcript, the test command passes in the transcript, every applicable review gate reports clean, and the work is committed on a feature branch and opened as a PR for review (not merged to main). A blocked entry never counts as done. Never report success without the supporting output. <forger: done>

<forger: next>
```

## Present it

Then present to the user: a one-line pointer to the brief file ("Full brief written to `.claude/goals/<YYYYMMDD>-<slug>.md`, ledger in `.claude/goals/<YYYYMMDD>-<slug>/`. Review them if you like."), the **pointer-goal block** (above) in a fenced code block under the label **"Your `/goal` brief (copy/paste steps follow the block):"**, and exactly this recipe line: **"Copy the block above (not this line), type `/goal `, paste, and send. Claude reads the full brief file on turn one, then works autonomously until every Verify item passes and shows its evidence. Prefer to drive it yourself? Run `/jack-it-up` instead."** (`/goal` is a built-in on recent Claude Code versions; if it's unavailable, the same pointer works pasted as an ordinary message.)

**Adapt, don't pad.** Use the real test command you detected (or the repo's documented one). If the repo has no test runner yet, make the first Verify item *"stand up a test runner and add passing tests for the new behavior"* rather than naming a command that doesn't exist. For non-code work (docs, research, infra config), recast the Verify items into checkable artifacts for that kind of work — e.g. "the doc builds and every code sample runs", "the research answers all N questions with cited sources" — instead of forcing a test-suite line. Name real files; cite real evidence. If a detail would be guesswork, make the smallest honest statement instead of inventing it.
