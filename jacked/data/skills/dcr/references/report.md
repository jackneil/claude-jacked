# /dcr report templates (steps 16 and 17)

Read this file when the run ends. The three verdicts are defined under REPORTING in SKILL.md. Collapse each clean lens to one line and rank LOW findings by impact times effort.

16. **Report clean pass**:
    ```
    ## DCR Clean Pass ✓

    **Tier:** [SMALL/MEDIUM/LARGE] — [one-line justification]
    **Waves run:** [N] | **Agents spawned:** [N] of [budget]
    **Lenses reviewed ([M] of 12):**  <!-- the ([PERSONA]) suffix appears at the LARGE tier only -->
      ✓ Guardrails — Wave 1 ([PERSONA])
      ✓ Logic & Edge Cases — Wave 1 ([PERSONA]), rechecked Wave 2 (1 issue fixed)
      ⊘ Access Control — skipped (not relevant)
      ... (one line per lens)
    **Engine:** Codex ([model], effort [effort]; [N] reviewers, [N] Claude fallbacks) / Claude
    **Frontend design:** ✓ Reviewed (N findings) / ⊘ Skipped
    **Pre-mortem analysis:** ✓ [N] scenarios analyzed ([N] findings) / ⊘ skipped (tier below LARGE)
    **Diagnostics:** ✓ lint/type/tests green ([N] tests) / ⊘ no toolchain detected — skipped / n/a (PLANNING)
    **Issues found and fixed:** [count] ([which lenses/pre-mortem])
    **Unconfirmed findings (not actioned):** [list with reason, or "none"]
    **Pre-existing findings filed, not fixed here:** [issue links with file:line, or "none"]
    **Context sources:** [list of discovered files]
    **Verdict:** Ready to Merge — all selected lenses clean, no confirmed CRITICAL/MEDIUM. (If advisory LOW/unconfirmed items remain, report **Needs Attention** instead and list them.)
    **Next step:** [one sentence — e.g. "Commit and open the PR." or "N LOW items remain; merge if cheap-or-irrelevant, else address first."]
    ```

    **Memory vault (guarded, judgment-based):** on a clean final pass ONLY, if the memory vault is enabled (`jacked memory status --quiet` exits 0; skip silently otherwise), record any notable ARCHITECTURAL decision the review surfaced as a decision note: `jacked memory add --type decision --title "<decision>" --body "<the decision + the reasoning that settled it>"`. This is a rare, high-signal capture: most clean passes surface no such decision and record nothing. Never store a routine fix or a finding. If the vault is off, do nothing.

17. **Report cap reached** (wave cap hit — default 2, LARGE-tier third wave, or the user-configured cap — or a fixed bug class came back):
    ```
    ## DCR Cap Reached ([N] waves)

    **Tier:** [SMALL/MEDIUM/LARGE] | **Agents spawned:** [N] of [budget]
    **Engine:** Codex ([model], effort [effort]; [N] reviewers, [N] Claude fallbacks) / Claude
    **Covered:** [list of covered lenses]
    **Still failing:** [list of lenses still in needs_recheck with latest issues]
    **Summary:** [what was fixed vs what remains]
    **Pre-existing findings filed, not fixed here:** [issue links, or "none"]
    **Verdict:** Needs Work — wave cap reached with confirmed CRITICAL/MEDIUM still open.
    **Next step:** [If an open finding is a class an earlier wave fixed, now found branch-introduced at a location no earlier wave listed (not a half-fix of a listed instance): "Rethink the approach: run /redo. The same bug keeps coming back." If a third wave still found other branch-introduced defects: "Split the PR — the fixes outgrew the stated scope." Otherwise: "Fix the listed issues, then re-run /dcr."]
    ```
