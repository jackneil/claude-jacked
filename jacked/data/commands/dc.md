---
description: "Shortcut for /dcr inline: review a small change in the main loop with no agents, and fix what the review confirms. /dc grill runs /dcr grill."
disable-model-invocation: true
---

Invoke the `dcr` skill with the arguments `inline $ARGUMENTS` and follow it. A change above the SMALL tier leaves inline mode there and gets the full engine, which dispatches the `double-check-reviewer` agent. A request to stress-test or challenge a plan, a diff or code is a review too. Only when `grill` is the first argument, or the user asks to be questioned themselves ("grill me", "challenge me", "poke holes in my thinking"), do not invoke the skill: Read `~/.claude/skills/dcr/references/grill.md` (Claude Code) or `~/.agents/skills/dcr/references/grill.md` (Codex, Antigravity) and follow it directly, never through a repo copy of `/dcr`, because an old copy has no grill mode. If the file is missing, stop and say to run `jacked install`.
