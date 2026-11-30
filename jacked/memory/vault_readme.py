"""The README.md that ``jacked memory init`` writes at the top of a new vault.

``jacked.memory.vault.init_vault`` writes this text. It is a module of its
own so that the vault core stays inside the module size budget.
"""

VAULT_README = """# jacked memory vault

This is jacked's cross-repo memory. It is a plain git repo full of markdown that
agents read with normal file tools (grep + the per-group `index.md`). There is no
database, no embeddings, and no server.

## Layout

```
vault/
  README.md                 this file
  vault.json                repo -> group mapping (version 1)
  groups/<group>/
    index.md                one line per note, with a hook phrase
    hot.md                  current progress slice (overwritten, not appended)
    decision/*.md           typed atomic notes, one fact per file
    convention/*.md  vision/*.md  reference/*.md  progress/*.md
    episodic/<repo>/        session history (added by later milestones)
  strategy/                 cross-group notes
  archive/                  retired notes
```

## Notes

Every note is one fact in its own file with validated frontmatter:

```
---
type: decision            # decision | convention | vision | reference | progress
repos:
  - github.com/owner/repo
group: <group>
created: 2026-07-18
updated: 2026-07-18
tags:
  - candidate             # marks an unreviewed auto-capture
superseded_by: <note>     # only on a superseded decision
---

The fact, written in the vocabulary a future query would use.
```

## Finding things

Start at the group's `hot.md`, then its `index.md`, then grep the note bodies.
`jacked memory search <query>` does exactly this, in that order.
"""
