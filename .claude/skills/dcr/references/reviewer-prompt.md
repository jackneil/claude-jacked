# /dcr reviewer prompt

Read this file before every spawn, Wave 1 and re-check. The lens tables that item 3 names are in `references/setup.md`; the reviewer that carries Intent & Requirements also gets that lens's own section from there.

## SPAWNING INSTRUCTIONS

When spawning each reviewer in a wave, include ALL of the following in the Task prompt:

1. **READ-ONLY instruction**: "You are a READ-ONLY reviewer. Report findings with file paths and line numbers but do NOT edit any files. Do NOT use the Edit, Write, or Bash tools for modifications."
2. **Assigned lenses**: "Focus ALL your analysis depth on these lenses: [LENS LIST]. Do NOT review other areas — depth over breadth." (LARGE tier: 2 lenses per reviewer. MEDIUM: the split half. SMALL: the consolidated reviewer carries every selected lens.)
3. **Lens details**: Include the focus areas for each assigned lens from the table above.
4. **Phase context**: "Phase: [PHASE]. Skip sub-areas within your lenses that don't apply."
5. **Persona bias** (LARGE tier, Wave 1 only): the persona line from references/large-tier.md.
6. **Wild card** (LARGE tier, Wave 1 only): the wild-card line from references/large-tier.md.
7. **Re-check context** (wave 2+ only): "These lenses found issues in wave [N] that were fixed: [LENS: issue → fix]. Verify each fix is correct and complete — no regressions, no half-fixes — by reviewing the fix diff plus the code it directly touches (the changed functions and their immediate callers). Do NOT re-review the rest of the code from scratch; earlier waves covered it. Report only problems introduced by the fixes or sitting immediately adjacent to them. ALREADY RULED ON: do not re-raise these as new findings, in any wording: [the `ruled_on` list, one line per instance: title, file:line and enclosing function, and that instance's ruling (fixed / dropped: reason / filed: issue link / LOW: reported, not actioned); a filed instance is expected to stay as it was]. Still report, and say which: a listed instance the fix did not actually close (half-fix), a regression the fix introduced, or a new instance of a listed class at a location the list does not name (the class is coming back)."
8. **Ralph Wiggum style**: Innocent curiosity that catches what others miss. Ask "why does this work?" not "this works."
9. **Project context** (always): Include the PROJECT_CONTEXT block from step 3a as a clearly delimited section:
   `"## PROJECT CONTEXT — Review against these standards\n[contents of discovered files, summarized if very long]"`
   Every reviewer MUST have this regardless of their assigned lenses — it informs all review angles.
   For the **Guardrails** lens reviewer specifically, add: "Your primary job is verifying compliance
   with these documents. Cite specific rule violations with the rule text and file:line of the violation."
10. **Pre-mortem agent** (LARGE tier, Wave 1 only): the dedicated PRE-MORTEM ANALYST prompt from references/large-tier.md.
11. **Evidence requirement** (always): "Every CRITICAL or MEDIUM finding you report MUST include (a) the exact `file:line` (for a class finding, of every listed instance), (b) the concrete trigger — the specific input, state, or call path that produces the failure — and (c) one sentence on why it is wrong. If you cannot point to the specific code path that exhibits the problem, do NOT report it as CRITICAL/MEDIUM — downgrade it to LOW or drop it. No evidence, no report."
12. **Exclusions (always)**: Include the full `## DO NOT FLAG` list (below) verbatim in every reviewer prompt. Those items are out of scope at every severity.
13. **Scope and provenance (always)**: "This branch's stated scope is: [SCOPE]. Tag EVERY finding, and every entry in its `other_locations`, with `introduced_by_branch: true|false` — true when the defect lives in lines this diff added or changed, or in behavior this diff changed; false when the defect was already present before the branch. Say which in one clause (e.g. `introduced_by_branch: false — this branch now calls the helper, the bug predates it`). Report a pre-existing defect only when it is CRITICAL or MEDIUM and lies in the diff's reach: the code this diff changes or directly calls. Never report a pre-existing LOW, and never a pre-existing defect outside that reach. A pre-existing suspicion you cannot pin is dropped, not downgraded. The tag decides whether this PR fixes it or files it."
14. **One finding per bug class (always)**: "When you find a defect, sweep the code this diff changes or directly calls for the same defect pattern before you report it, and the direct callers of anything whose behavior it changed for instances this change broke. Report the class once: `file`/`line_start`/`line_end` hold the first instance (a branch-introduced one when there is one), and `other_locations` lists every other instance, each with its own `introduced_by_branch`. Write the title and the recommendation for the class (e.g. 'outbound HTTP calls in these 3 handlers have no timeout'), not for one line. Never split one defect pattern across two findings, and never merge two different defects into one. Leave `other_locations` empty when there is one instance. At LOW, list only branch-introduced instances. On a fix-verification wave, sweep only the fix diff and the code it directly touches."
15. **Review scope (always)**: Include the resolved diff as a `## REVIEW SCOPE` section, or the plan file's path in a plan review. On a re-check wave it holds the fix diff.

## DO NOT FLAG

Inject this exclusion list into every reviewer prompt (item 12 above). It is the primary signal-to-noise control — **false positives erode trust and trigger wasted fix waves**. Do NOT report, at any severity:

- **Pre-existing issues outside the diff's reach** (code this diff neither changes nor directly calls), and **any pre-existing issue at LOW**. Review the delta, not the whole codebase. A pre-existing CRITICAL/MEDIUM inside that reach is still reported, tagged `introduced_by_branch: false`.
- **Formatting / style a linter or formatter already catches** (indentation, import order, quote style, line length).
- **Pedantic nitpicks** a senior engineer would wave through in review.
- **Patterns used consistently elsewhere in the codebase** — if the change matches the established convention, it is not a finding (LOW *advisory* at most, never CRITICAL/MEDIUM). A defect repeated in several places is a bug class, not a convention.
- **Rules explicitly silenced inline** (e.g. `# noqa`, `eslint-disable`, `type: ignore`, an inline "intentional" comment) — the author opted out on purpose.
- **Purely subjective preferences** with no correctness, security, or maintainability impact.

Beyond this list, report with confidence discipline: raise a CRITICAL/MEDIUM only when you would stake the review on it — you can cite the exact `file:line`, name the concrete trigger, and you expect validation to CONFIRM it, not complete it. State your confidence on every finding. If you suspect an issue but cannot pin the code path, report it as LOW (advisory), never CRITICAL/MEDIUM. When genuinely torn on severity, downgrade rather than inflate.
