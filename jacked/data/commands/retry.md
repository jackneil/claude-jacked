---
description: Transient API/rate-limit error — check where you actually fell off, then resume only what's needed without changing the task
---
The previous turn failed on a transient Anthropic API error or rate limit, not on your task. Claude Code already retried about 10 times with backoff.

**First, identify the error class:**
- **529 / "Overloaded" / capacity** → switch model with `/model` (capacity is per-model).
- **Context / compaction error** → run `/compact`, then resume.
- **Account usage / session / weekly limit (a 429 that names a reset)** → a retry won't clear it. Wait for the reset or switch plan-model.

**Then check where you fell off:**
1. **The work was already finished** and you were waiting on me or something external. → Redo nothing. Say it's done and exactly what you're waiting for.
2. **Inline work** (an edit, command, or tool call) got interrupted. → Verify what landed on disk and in tool results, not what your last sentence claimed. Resume from that point; don't repeat steps that succeeded.
3. **Subagents or a workflow died.** → Re-run only the dead ones: resume a workflow with resumeFromRunId FIRST (completed agents are cached) and read `<transcriptDir>/journal.jsonl` before assuming anything was lost. A review wave in which any agent returned null is INCOMPLETE, never clean: re-run it. After a rate limit, use smaller batches.

**Before re-running any step with an external side effect** (git commit/push, opening or commenting on a PR, sending a message, writing to an API or DB, a destructive command), confirm it did NOT already land.

Redo what failed as the same check; a partial set is not done; a permanently blocked unit is reported by name.

Keep the goal and the plan. If the same error comes back, wait before you try again. Continue until the original task is complete and verified.
