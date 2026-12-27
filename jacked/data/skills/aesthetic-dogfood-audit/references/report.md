# Dogfood audit: fix and report

## Fix-at-source (when fixing, not just flagging)

If a value is wrong in many places, fix the shared theme class / CSS token / component /
state handler ONCE — don't sprinkle per-instance overrides. High-leverage examples:
`tabular-nums` on the table-cell + `:root`; a default text color on a light-themed layout
root; a global `:focus-visible` outline; a single store/query-invalidation fix that makes
*every* list refresh after a mutation (kills a whole class of stale-data bugs). Use an
**outline**, not a box-shadow ring, for focus — box-shadow rings get clipped by
`overflow-hidden` wrappers.

## Output — scan wide, report tight

**Scan posture** (during the walk): "nothing is fine" — flag everything the measure, the
interaction, the data cross-check, or your eye catches. **Report posture:** a *ranked,
capped, confidence-gated* defect log so a real Blocker never drowns under nits.

- **Severity ladder:** `Blocker` (a flow that doesn't work — modal won't open, action
  doesn't persist/update, wrong data, unreachable/unreadable UI, a11y-blocking) > `High`
  (clearly wrong and hits every page — misaligned columns, failed contrast, a frequent
  action undiscoverable) > `Medium` (a noticeable miss on one surface) > `Nit`. Lead with
  Blocker/High; **functional & data-accuracy defects outrank cosmetic ones.**
- **Confidence gate:** report a finding only when you can name the measured failure, the
  reproduction (what you clicked → what happened vs. what should), or the token/rule it
  violates. Suppress pure preference.
- **Cap, don't wall:** after Blocker/High, keep the highest-signal Mediums and a handful of
  Nits — **group entries that share one fix-at-source.** A wall of 80 unranked items is a
  failed report.

Table: `persona · workflow · page · width · lens (F1/F2/F3/B1–B9) · severity · what's wrong
(repro) → fix · status`. Organize by persona → workflow so the reader sees the journey. If
you also fixed, ship one small, independently-reviewable change per slice and re-verify.
