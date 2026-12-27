---
description: "Shortcut for /dcr inline: review a small change in the main loop with no agents. /dc grill runs /dcr grill."
disable-model-invocation: true
---

Invoke the `dcr` skill with the arguments `inline $ARGUMENTS` and follow it. If the arguments ask to be grilled ("grill", "challenge me", "prove this works", "poke holes", "stress test this", "be adversarial"), do not invoke the skill: Read `~/.claude/skills/dcr/references/grill.md` (Claude Code) or `~/.agents/skills/dcr/references/grill.md` (Codex) and follow it directly, never through a repo copy of `/dcr`, because an old copy has no grill mode. If the file is missing, stop and say to run `jacked install`.
