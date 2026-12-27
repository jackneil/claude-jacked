"""The tiered dispatch-shape budget must reach every fan-out mechanism.

Issue #130: `/dcr` carried the right shape (1 / 2 / fan-out reviewers by
tier, fix-verification-only re-checks) but nothing auto-loaded carried it into
hand-written Workflow scripts, so "ultracode" runs fell back to the built-in
"cost is not a constraint" doctrine and a 260-line review spawned 38 agents.
These tests pin the installed guidance, not model behaviour.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests._skill_text import skill_text

DATA = Path(__file__).resolve().parents[2] / "jacked" / "data"


def _read(relative: str) -> str:
    return (DATA / relative).read_text(encoding="utf-8")


def _budget_section(text: str) -> str:
    return text.split("## Budget first", 1)[1].split("## The lanes", 1)[0]


def test_chain_of_command_opens_with_the_budget_before_the_lanes():
    """The budget is the most important part and the skill is injected into
    every session, so it leads: title, one-line purpose, then the budget."""
    text = _read("skills/chain-of-command/SKILL.md")
    body = text.split("---", 2)[2]
    headings = [line for line in body.splitlines() if line.startswith("## ")]
    assert headings[0] == "## Budget first"
    assert text.index("## Budget first") < text.index("## The lanes")
    assert text.index("## Budget first") < text.index("## Hard rules")


def test_chain_of_command_carries_the_dispatch_shape_budget():
    text = _read("skills/chain-of-command/SKILL.md")
    section = _budget_section(text)
    assert "SMALL at most 4, MEDIUM at most 8, LARGE at most 16" in section
    assert "finders, fixers, verifiers, critics" in section
    assert "Tier first" in section
    assert "Finding verification is main-loop work" in section
    assert "No verifier agents at SMALL or MEDIUM" in section
    assert "never one per raw finding" in section
    assert "Two review waves, maximum" in section
    assert "Incomplete is not clean" in section
    assert "filter(Boolean)" in section and "resumeFromRunId" in section
    # The budget section binds every mechanism, not just /dcr.
    for mechanism in ("Agent tool", "Workflow scripts", "/swarm", "agent teams"):
        assert mechanism in section
    # The remaining dispatch-shape rules live under Hard rules.
    assert "Effort on every `agent()` call" in text
    assert "Reviewer engine" in text and "Codex" in text
    assert "Usage-aware fan-out" in text and "jacked usage --json" in text
    assert "One reviewer per artifact, and continue it" in text
    # #419: SendMessage to a Workflow agent starts a second writer, so each
    # sentence that names the tool names the kind of agent it is about.
    sends = [part for part in re.split(r"(?<=[.:;]) ", text) if "SendMessage" in part]
    assert len(sends) == 2 and "Agent-tool subagent" in sends[0] and "Never SendMessage a Workflow agent" in sends[1]
    assert "Research fan-out" in text and "4 lanes by 5 searches" in text


def test_chain_of_command_makes_ultracode_subordinate_to_the_budget():
    """Jack, 2026-10-01: the tier budget beats ultracode."""
    section = _budget_section(_read("skills/chain-of-command/SKILL.md"))
    assert '"ultracode" is subordinate to the tier' in section
    assert "a menu of shapes, never a budget" in section
    assert "this section wins whenever they disagree" in section
    for pattern in ("loop-until-dry", "N refuters per finding", "judge panels"):
        assert pattern in section
    assert '"token cost is not a constraint"' in section
    # The /goal pointer rule travels with the budget.
    assert 'never carries "ultracode" or "use dynamic workflows" into a `/goal` pointer' in section


def test_chain_of_command_stays_compact():
    """Injected into every session by the SessionStart hook: every char costs."""
    from jacked.data.hooks.chain_of_command_context import _strip_frontmatter

    body = _strip_frontmatter(_read("skills/chain-of-command/SKILL.md")).strip()
    assert len(body) < 9500, len(body)


def test_chain_of_command_dispatch_shape_is_injected_by_the_session_hook():
    """The hook strips frontmatter and injects the whole skill body; the budget
    must sit inside the body, before the Acknowledgement the hook tells the
    model to skip."""
    text = _read("skills/chain-of-command/SKILL.md")
    assert text.index("## Budget first") < text.index("## Acknowledgement")


def test_dcr_validates_findings_in_the_main_loop_by_default():
    core = skill_text("dcr", ())  # SKILL.md alone: these must survive a compaction
    assert "never one validator per raw finding" in core
    assert "per CLUSTER of related findings" in core
    assert "Re-check waves review the fix DELTA only" in core
    assert "The FULL suite runs once, on a frozen tree, as the final gate" in skill_text("dcr")


def test_retry_resumes_from_the_journal_and_treats_dead_agents_as_incomplete():
    text = _read("commands/retry.md")
    assert "resumeFromRunId FIRST" in text
    assert "journal.jsonl" in text
    assert "INCOMPLETE, never clean" in text


def test_brief_templates_review_via_dcr_tiers_and_never_carry_ultracode():
    for relative in (
        "skills/whats-next/SKILL.md",
        "commands/goal-maker.md",
        "commands/bhag.md",
        "templates/goal-brief.md",
    ):
        text = _read(relative)
        assert "/dcr" in text, relative
        # The phrase may only appear inside the prohibition, never as advice.
        for phrase in ("ultracode", "use dynamic workflows"):
            for line in text.splitlines():
                if phrase in line:
                    assert "never" in line, (relative, line)


def test_behaviors_rule_makes_review_triggers_proportional():
    text = _read("rules/jacked_behaviors.md")
    assert "Review depth is proportional" in text
    assert "Exactly one party runs the browser gate per review round" in text


def test_backstop_lets_a_review_loop_converge():
    text = _read("rules/jacked_behaviors.md")
    assert "A review loop is the one exception" in text
    assert "converges by the /dcr rule" in text
    assert "split it rather than review again" in text


def test_chain_of_command_scopes_reviews_and_converges():
    text = _read("skills/chain-of-command/SKILL.md")
    assert "**Scope and provenance on every review dispatch.**" in text
    assert "`introduced_by_branch: true|false`" in text
    assert "A review loop converges" in text
    assert "split the PR instead of reviewing again" in text
    assert "Exhaustive on the FIRST pass of any task; convergent after that." in text
    assert "The gate runs ONCE per goal, at the very end" in text
    assert "LOW findings go to the main loop unverified" in text
    assert "only at CRITICAL/MEDIUM and only inside the diff's reach" in text
    assert "One finding per bug class, every instance listed" in text


def test_dc_is_the_inline_mode_of_dcr_and_spawns_no_agent():
    """The one path for a small change that costs zero agents. A mode that
    still spawned a reviewer would bill every small change for a full wave."""
    assert "`inline $ARGUMENTS`" in _read("commands/dc.md")
    modes = skill_text("dcr", ()).split("## MODES", 1)[1].split("\n## ", 1)[0]
    assert "for a SMALL change only" in modes
    assert "spawn no agent of any kind" in modes
    assert "If the tier comes out MEDIUM or LARGE, say so in one line and run the normal engine" in modes
    # The inline review keeps the finding rules and the gates the agent path has.
    assert "Read `references/reviewer-prompt.md` too and hold your own pass to its items 9 and 11 to 15" in modes
    assert "Setup, the diagnostic pre-gate, validation, the fix phase and the verdict rules apply unchanged" in modes
    setup = _read("skills/dcr/references/setup.md")
    assert "Guardrails and Intent & Requirements are always included." in setup
    assert "plus Guardrails and Intent & Requirements when the list omits them" in setup  # a config's planning lenses
    assert "**NEGATIVE-REQUIREMENTS sub-check (every time):**" in setup
    # Grill mode stays interactive and agent-free. /dc reads it past a repo copy
    # of an older engine, which has no grill mode and would run a review instead.
    assert "Read `~/.claude/skills/dcr/references/grill.md` (Claude Code)" in _read("commands/dc.md")
    assert "follow it directly, never through a repo copy of `/dcr`" in _read("commands/dc.md")
    assert "No tier, no agents, no report." in modes
    assert "Do NOT spawn a subagent." in _read("skills/dcr/references/grill.md")


def _rule_cadence() -> list[str]:
    """The sentences of the Gate cadence rule, read from the rules file so no test restates them."""
    rules = _read("rules/jacked_behaviors.md").splitlines()
    line = next(row for row in rules if row.startswith("- **Gate cadence:"))
    return re.split(r"(?<=\.) (?=[A-Z])", line.removeprefix("- ").replace("**", ""))


def test_the_goal_brief_template_carries_the_cadence_of_the_rule():
    """#367: the rule gained the `jacked tests affected` command and the
    subagent sentence, and the forged briefs never got them, because the test
    compared the forgers with each other. A sentence about /bhag or about
    writing a brief is not for the run that reads one, so it stays out."""
    sentences = _rule_cadence()
    not_for_a_run = [s for s in sentences if "/bhag" in s or s.startswith("A brief ")]
    assert len(not_for_a_run) == 2 and len(sentences) > 8, sentences
    brief = _read("templates/goal-brief.md")
    cadence = next(row for row in brief.splitlines() if "Gate cadence:" in row)
    for sentence in sentences:
        assert (sentence in cadence) == (sentence not in not_for_a_run), sentence


def test_each_forger_reads_the_one_brief_template():
    """Install writes the template to one place, and a repo copy carries its own.
    A copy for another harness that names a different path, or a forger that goes
    on without the file, forges a brief with no ledger rules and no gate cadence."""
    from jacked.antigravity._generate import command_to_antigravity_skill
    from jacked.codex._generate import _command_skill_md
    from jacked.codex.installer import _skill_engine_prompt

    bhag = DATA / "commands" / "bhag.md"
    copies = {
        "goal-maker": _read("commands/goal-maker.md"),
        "whats-next": _read("skills/whats-next/SKILL.md"),
        "bhag": _read("commands/bhag.md"),
        "bhag on Codex": _command_skill_md(bhag),
        "bhag on Antigravity": command_to_antigravity_skill(bhag),
        "whats-next as a Codex prompt": _skill_engine_prompt(DATA / "skills" / "whats-next" / "SKILL.md"),
    }
    for name, text in copies.items():
        assert (
            "Read `goal-brief.md` beside this file or, if it is not there, "
            "`~/.claude/jacked-templates/goal-brief.md` ("
        ) in text, name
        assert "If neither is there, stop and tell the user to run `jacked install`." in text, name


GATE = (
    "The gate is the merge check the repo's instruction files document, plus the full test command where they "
    "document no narrower check or the diff touches what they call broad."
)


def test_the_gate_runs_once_per_goal_never_per_milestone():
    """Jack, 2026-11-03: a 16-milestone goal ran a full local gate plus a hosted
    CI round per milestone. The gate and hosted CI run ONCE per goal, at the
    very end; milestones get targeted tests only. #413: a repo that documents a
    narrower merge check pays for that check. A file with its own version of the
    gate sends a run back to the full suite, so each one has the same sentence."""
    for relative in ("rules/jacked_behaviors.md", "skills/chain-of-command/SKILL.md"):
        text = _read(relative)
        assert "ONCE per goal, at the very end" in text, relative
        assert "never per milestone" in text, relative
        assert GATE in text, relative
    verify = _read("templates/goal-brief.md").split("\nVerify: ", 1)[1]
    assert GATE in verify and "the gate passes in the transcript" in verify  # the judge sees only this part
    for relative in ("commands/goal-maker.md", "skills/whats-next/SKILL.md"):
        assert "if they name none, look in `AGENTS.md` at the repo root" in _read(relative), relative
    # The old wording lived in exactly these two engines.
    for name in ("dcr", "chain-of-command"):
        assert "per PUSH" not in skill_text(name), name
    assert skill_text("dcr").count("never per milestone") == 2  # the pre-gate line and the fix-phase line
    behaviors = _read("rules/jacked_behaviors.md")
    assert "every test file that imports or reads a changed file" in behaviors
    assert "In `/bhag` a cell is the merge unit" in behaviors
    assert (
        "If it fails: fix with targeted tests, re-run the failing tests, "
        "then run the gate once more." in behaviors
    )
    assert "for a `SKILL.md`, grep its parent directory name" in behaviors
    assert "(outside a goal, once per push; a /bhag cell is its own batch)" in _read("skills/chain-of-command/SKILL.md")
    bhag = _read("commands/bhag.md")
    assert "Run only the targeted tests while building the cell" in bhag
    assert "every test file that imports or reads a changed file" in bhag
    assert "run the gate ONCE" in bhag and "never after each edit" in bhag and GATE in bhag


def test_merge_mode_stacks_milestones_and_merges_once_at_the_end():
    """MERGE mode no longer gates, pushes and merges each milestone before the
    next starts. Every PR opens against main (a stacked base relies on a
    retarget GitHub performs only when the merged head branch is deleted), the
    base is confirmed before each merge, and the ledger records a milestone as
    done at its commit so a resumed run never rebuilds it."""
    goal = _read("commands/goal-maker.md")
    assert "milestones stack" in goal
    assert "no PR, no CI wait and no merge between milestones" in goal
    assert "every PR against `main`" in goal
    assert "only when the merged head branch is deleted" in goal
    assert "`gh pr view <PR#> --json baseRefName` reads the repo's default branch (else STOP)" in goal
    assert "gh pr merge --merge --delete-branch <PR#>" in goal
    assert "on the branch of the milestone that introduced it" in goal
    assert "evidence holds the branch name and the commit SHA" in goal
    assert "the merged PR number in its evidence" in goal
    assert "until the current one's PR has fully merged" not in goal
    assert "branches off the branch of the last DONE milestone" in goal
    assert "A blocked milestone gets no PR and nothing branches off it" in goal
    assert "gh pr update-branch <PR#>" in goal and "shows BEHIND" in goal
    assert "At merge time, append the merged PR number" in goal
    assert "the first done entry with no merged PR number" in goal


def test_the_second_full_run_is_conditional_on_a_failure():
    """A green first run is the one gate. The old wording ("Fix what it finds
    ... Then run the full test command once more") ran a second full suite on a
    green tree, which contradicts ONCE."""
    for relative in ("rules/jacked_behaviors.md", "templates/goal-brief.md"):
        text = _read(relative)
        assert "If it fails: fix with targeted tests" in text, relative
        assert "Fix what it finds" not in text, relative
        assert "Then run the full" not in text, relative
    assert "On a fail: targeted fix" in _read("skills/chain-of-command/SKILL.md")


REVIEW_COST = "a review fix that changes code costs one re-gate"


def test_reviews_run_beside_the_one_gate_never_before_it():
    """Gate cadence duty 2: an audit that runs before the first gate cost an
    hour on 2026-10-12, and the gate then failed on checks no review can see."""
    for relative in ("rules/jacked_behaviors.md", "templates/goal-brief.md"):
        text = _read(relative)
        assert "Run any /dcr and /cso review of the combined tree beside that one gate" in text, relative
        assert "as read-only reviews, not before it" in text, relative
        assert REVIEW_COST in text, relative
    dcr = skill_text("dcr")
    assert "run this review beside that one gate over the same combined tree, not before it" in dcr
    assert "the end-of-goal review runs beside that gate, not before it" in dcr
    assert dcr.count(REVIEW_COST) == 2  # the pre-gate line and the fix-phase line
    bhag = _read("commands/bhag.md")
    assert "Run /dcr and /cso beside the step 4 gate over the same tree, not before it" in bhag
    assert REVIEW_COST in bhag
    assert "Reviews run beside that gate." in _read("skills/chain-of-command/SKILL.md")


def test_verify_item_says_the_test_command_runs_once_at_the_very_end():
    """Nothing pinned the Verify checklist; a brief could keep the Approach
    wording and still ask the judge for a full run per milestone."""
    text = _read("templates/goal-brief.md")
    assert "run ONCE at the very end of the goal over the combined tree (never per milestone)" in text


def test_merge_mode_records_the_full_gate_so_a_resume_can_see_it():
    """Entries go done at commit, so a run resumed after the last done entry
    could not tell the pre-gate phase from the merge phase. The gate writes a
    line, the merge rule reads the line, and the boot drill runs the gate when
    the line is missing or stale."""
    goal = _read("commands/goal-maker.md")
    assert "append `full gate green at <sha>` to progress.md" in goal
    assert "progress.md holds a `full gate green at <sha>` line that is not stale" in goal
    assert "the local full gate was green" not in goal
    assert "it is stale when the top of the stack has moved past <sha>" in goal
    assert "a targeted CI-failure fix or a `gh pr update-branch` merge" in goal
    assert "that line is missing or stale, the boot drill's next step is the gate" in goal
    assert "(entry started, verify result, gate result, blocker, discovered work)" in goal


def test_merge_mode_resolves_the_default_branch_instead_of_assuming_main():
    goal = _read("commands/goal-maker.md")
    assert "`main` means the repo's default branch" in goal
    assert "gh repo view --json defaultBranchRef" in goal
    assert "baseRefName` reads `main`" not in goal


def test_merge_mode_routes_a_done_milestone_the_end_gate_cannot_save():
    goal = _read("commands/goal-maker.md")
    assert "a done milestone leaves the stack like a blocked one" in goal
    assert "never a history rewrite" in goal
    assert "run the gate once more over the new top of the stack" in goal
    assert "appends the new head SHA to the evidence of each entry whose branch moved" in goal


def _version_rows(readme: str) -> list[str]:
    """The rows of the Version History table, newest first. The first row
    is `Unreleased` while a change waits and the release number once it
    ships. A release renames the row, it does not move the text."""
    lines = readme.splitlines()
    start = lines.index("## Version History")
    return [line for line in lines[start:] if line.startswith("| **")]


def _version_row_that_mentions(readme: str, needle: str) -> str:
    """The newest Version History row whose text contains ``needle``."""
    return next(row for row in _version_rows(readme) if needle in row)


def test_readme_version_history_names_the_cadence_change():
    readme = (DATA.parents[1] / "README.md").read_text(encoding="utf-8")
    row = _version_row_that_mentions(readme, "run once per goal")
    assert row.startswith("| **Unreleased**") or row.startswith("| **0.")
    assert "`full gate green at <sha>`" in row
