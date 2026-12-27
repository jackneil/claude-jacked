# /checkpoint resume

## Resume Flow

When the user runs `/checkpoint resume` or `/checkpoint resume {slug}`:

### Step 1: Find checkpoint

```bash
CHECKPOINT_DIR=".claude/checkpoints"
if [ -d "$CHECKPOINT_DIR" ]; then
  # Glob both .html (current) and .md (pre-0.43.2 legacy) so old checkpoints still resume.
  ls -1t "$CHECKPOINT_DIR"/*.html "$CHECKPOINT_DIR"/*.md 2>/dev/null | head -10
else
  echo "NO_CHECKPOINTS"
fi
```

If no slug specified, find the most recent file with `in-progress` status. For HTML checkpoints, status lives in `<meta name="jacked:status" content="in-progress">`. For legacy Markdown checkpoints, it's in the YAML `status:` field. If a slug is given, match the file `*-{slug}.html` first, then `*-{slug}.md`.

### Step 2: Branch check

```bash
CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null)
```

Read the branch from the checkpoint: for HTML checkpoints, `<meta name="jacked:branch" content="...">`; for legacy Markdown checkpoints, the YAML `branch:` field. If it differs from the current branch, warn:

> "Checkpoint was created on branch **{branch}** but you are on **{current_branch}**. Context may not apply. Continue anyway?"

Do NOT auto-switch branches.

### Step 3: Freshness check

The checkpoint captured a snapshot of repo state at save time. If the repo moved on since, the **Current State** section is stale and should not be trusted verbatim. Compare the saved fingerprint to now:

```bash
SAVED_SHA="{value of <meta name=\"jacked:head_sha\">, empty for legacy checkpoints}"
CURRENT_SHA=$(git rev-parse HEAD 2>/dev/null)
if [ -n "$SAVED_SHA" ] && [ "$SAVED_SHA" != "$CURRENT_SHA" ]; then
  git log --oneline "$SAVED_SHA..HEAD" 2>/dev/null | wc -l   # new commits since save
fi
git status --short 2>/dev/null | wc -l                       # current dirty-file count
```

If `head_sha` is present and differs, or the current dirty-file count differs from the saved `dirty_files` meta, surface a one-line warning before presenting the checkpoint:

> "⚠ State has moved since this checkpoint: **{N} new commits**, **{M} files changed**. Treat *Current State* / *Gotchas* as possibly stale and re-verify against the live tree."

If `head_sha` is missing (legacy checkpoint), skip silently; there is nothing to compare. Never block resume on this; it's a heads-up, not a gate.

### Step 4: Auto-load referenced files with budget

Read files in priority order. Track total lines loaded.

1. Files from `plans_in_progress` (HTML: `<meta name="jacked:plans_in_progress" content="path1;path2">`; legacy MD: YAML `plans_in_progress` frontmatter), highest priority, defines remaining work
2. Files from `research_files` (HTML: `<meta name="jacked:research_files">`; legacy MD: YAML `research_files` frontmatter), decision context
3. Files from the Key Files section body (each row: `<code>path/to/file</code>: description` in HTML, or `- path/to/file: description` in MD)

For each file:
- If it doesn't exist: warn "Referenced file {path} no longer exists (may have been renamed/deleted since checkpoint)" and continue
- If total lines loaded would exceed ~3000: stop loading. Present remaining as "Also referenced (not loaded): {list}" so the user can request specific ones.

**Goal-directed loading** (when `--goal "<next task>"` was passed): rank the candidate files by relevance to the stated goal *before* applying the budget, load the plan/research/key files that bear on that task first, and let the lower-relevance ones spill into "Also referenced (not loaded)". The goal narrows what's worth pulling into context; don't burn the budget on files unrelated to the next task.

### Step 5: Present checkpoint

```
RESUMING CHECKPOINT
════════════════════════════════
Title:    {title}
Branch:   {branch}
Saved:    {timestamp, human-readable}
Status:   {status}
Loaded:   {N} referenced files ({total_lines} lines)
════════════════════════════════

{Checkpoint summary: What We're Working On + Remaining Work + Punted / Rejected + Current State + Gotchas}
```

Print the Punted / Rejected items directly after Remaining Work, so nobody picks up a rejected approach again by accident. An older checkpoint has no such section: say "No Punted / Rejected section (older checkpoint)" and do not invent one.

If a **project journal** exists (`.claude/PROJECT-NOTES.md`, see Complete Flow in `references/complete-list.md`), read it and fold its durable learnings into how you resume. It outlives any single checkpoint, so it's authoritative for recurring gotchas, user preferences, and non-obvious patterns.

### Step 6: Continue

**Plain resume** (no `--goal`): begin working on the first remaining work item.

**Goal-directed resume** (`--goal "<next task>"` was passed, or the user supplied a free-text goal on resume): don't replay the full snapshot, launch the *next focused task* with exactly the context it needs. Synthesize a **next-task brief**:

1. **Goal**: restate the stated next task in one line.
2. **Relevant context**: only the decisions, session-context facts, punted or rejected items, and gotchas from the checkpoint that bear on this goal (drop the rest).
3. **Relevant files**: the subset of loaded files (ranked in Step 4) that matter for this goal.
4. **Proposed first steps**: the Remaining-Work items that advance this goal, in order.

Present the brief as a **proposed starting plan the user can edit before you begin**. Do not start executing until they confirm or amend it. (This mirrors Amp's handoff: a focused, reviewable launch beats a meandering full-context replay.)
