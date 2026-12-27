---
name: checkpoint
description: Save or resume a working-state checkpoint (git state, decisions, context, remaining work) so a new session picks up where you left off. Use on "checkpoint", "save progress", "where was I" or "resume". Claude Code crash, no checkpoint? Use /recover.
---

# Checkpoint

Save and resume working state. Captures git state, decisions made, research conducted,
session context, and remaining work so a new session picks up exactly where this one
left off, with full knowledge of what was learned, decided, and attempted.

## Commands

```
/checkpoint               save current session state
/checkpoint resume        load most recent in-progress checkpoint, auto-load all referenced files
/checkpoint resume {slug}  resume a specific checkpoint (slug from /checkpoint list)
/checkpoint resume {slug} --goal "<next task>"  goal-directed resume: extract only the context that
                           matters for that next task and propose a focused starting plan (see Resume Step 6 in references/resume.md)
/checkpoint complete      mark the most recent in-progress checkpoint (current branch) as completed
/checkpoint list          show all checkpoints for this project
```

## Flows

Each flow is one file beside this one. Read it before you start the flow, and again if a compaction lands in the middle of it. If a `references/` file is not there, say which one, tell the user to run `jacked install`, and stop. Do not improvise the flow.

### `/checkpoint`: read `references/save.md` now

1. Gather the git state.
2. Look for an in-progress checkpoint on this branch, and ask before you mark it completed.
3. Summarize the session into the ten sections, then run the secrets scan on the draft.
4. Choose which substantial findings get their own research file, and name those files.
5. Write the checkpoint as HTML from the template, then the research files that it names.
6. Show the confirmation.
7. Record a progress note when the memory vault is on.

### `/checkpoint resume`: read `references/resume.md` now

1. Find the checkpoint: the newest in-progress one, or the slug.
2. Compare its branch with the current one, and warn when they differ.
3. Compare its saved commit with HEAD, and warn when the repo moved on.
4. Load the files it names, in priority order and within the line budget.
5. Present the checkpoint, and read the project journal.
6. Start the first remaining item. With `--goal`, propose a starting plan and wait for a yes. The flow ends when this step starts, so a later compaction does not reload the file.

### `/checkpoint complete` and `/checkpoint list`: read `references/complete-list.md` now

- `complete`: set the status to completed, then offer to copy durable learnings to the project journal.
- `list`: show every checkpoint of this project in one table.

## Frontmatter Field Semantics

- `plans_in_progress`, `research_files`: **file paths** resolved against project root
- `active_lenses`: **lens filename stems** (e.g., `accessibility`, `api-ergonomics`). NOT frontmatter name field, NOT file paths.
- `head_sha`, `dirty_files`: repo fingerprint at save time, consumed by the freshness check (Resume Step 3 in `references/resume.md`). Optional; absent on legacy checkpoints (freshness check skips silently when missing).
- All list fields are optional. Missing fields = empty lists (backward compatible with older checkpoints).
- Older checkpoints may have deprecated fields (e.g., `files_modified`). Ignore on read.

## Rules

- **Never modify code** during checkpoint save, only read state and write checkpoint/research files.
- **Never write credentials or secrets** into a checkpoint, research file, or the project journal. Run the redaction scan of Save Step 3 in `references/save.md` (API keys, tokens, passwords, `.env` values, connection strings → `{REDACTED: …}` placeholders) before any write. These files may be committed to git, so a leaked key is a permanent leak.
- **Infer, don't interrogate**: use git state and conversation context. Only ask for a title if it genuinely can't be inferred.
- **Checkpoint files are append-only**: each save creates a new file. Never overwrite (except status changes via /checkpoint complete).
- **Atomic writes**: always write to temp file first, then rename.
- **Single-writer**: one Claude session per project at a time. No file locking needed.
- **Research file order**: write checkpoint FIRST (references research files speculatively), then write research files. If research write fails, checkpoint's missing-file handling covers it on resume.
