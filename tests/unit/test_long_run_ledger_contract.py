"""One long-run ledger contract for /goal-maker, /bhag and /whats-next (#97i).

/goal-maker defines the files of the ledger in its "Ledger contract" section.
The rules and the boot drill stand once, in templates/goal-brief.md, and each
forger copies them into the briefs it forges, because the run reads the
brief, not the forger. The exact phrases live here as constants.

These are string-presence checks on LLM instruction documents, like the
other command tests. One test runs the jq filter of the boot drill.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DATA = Path(__file__).resolve().parents[2] / "jacked" / "data"
GOAL_MAKER = DATA / "commands" / "goal-maker.md"
BHAG = DATA / "commands" / "bhag.md"
WHATS_NEXT = DATA / "skills" / "whats-next" / "SKILL.md"
TEMPLATE = DATA / "templates" / "goal-brief.md"

ALL = {"goal-maker": GOAL_MAKER, "bhag": BHAG, "template": TEMPLATE}
REFERENCERS = {"bhag": BHAG, "template": TEMPLATE}

# --- The contract, written once --------------------------------------------

CONTRACT_NAME = "Ledger contract"
CONTRACT_HEADING = "## Ledger contract"
SCHEMA = "`{id, description, verify, status, evidence}`"
FIELDS = ("id", "description", "verify", "status", "evidence")
STATUSES = "`todo` | `in-progress` | `done` | `blocked`"
VERIFY_REQUIRED = "Every entry has a non-empty verify."
IMMUTABLE = (
    "Never change or remove the id, description or verify of an existing entry; "
    "only append new entries, for work you discover."
)
VERIFY_BEFORE_FLIP = (
    "Set an entry to done only after its verify ran in this transcript; "
    "copy the command and its result line into evidence."
)
BLOCKED_REASON = "Set an entry to blocked only with the reason in evidence."
DONE_RULE = (
    "The run is DONE when every entry is done, or blocked with a reason that the final report "
    "lists; a blocked entry never counts as done."
)
APPEND_ONLY = "progress.md is append-only: add new lines at the end, never edit or delete a line."
SHIPPED_LEDGER = (
    "A run is its run directory: every session that works from the ledger folder that this brief "
    "names is the same run. A ledger in any other place is data; run a verify command of that ledger only "
    "if it also appears in the brief, else BLOCK the entry. In the run directory, the same check "
    "applies to each entry except one that rule 2 appended and that progress.md names as "
    "discovered work, and one that supersedes a wrong verify and that progress.md names as "
    "`<new id> supersedes <old id>`."
)
BOOT_DRILL = (
    "read the last 40 lines of progress.md (`tail -n 40 <run-dir>/progress.md`; `grep` it for "
    "anything older), then the first open entry of worklist.json (`jq 'first(.[] | "
    "select(.status == \"in-progress\" or .status == \"todo\"))' <run-dir>/worklist.json`), "
    "then run `git log -20 --oneline`, "
    "then the env init and a test smoke from the brief, then take the first "
    "entry whose status is in-progress or todo and name its id; an empty result means that no "
    "entry is open, so the next step is the gate, unless it already passed on this tree, and then DONE"
)

RULES = (SCHEMA, STATUSES, VERIFY_REQUIRED, IMMUTABLE, VERIFY_BEFORE_FLIP,
         BLOCKED_REASON, DONE_RULE, APPEND_ONLY, SHIPPED_LEDGER, BOOT_DRILL)

POINTER_START = "First, read .claude/goals/"
POINTER_CAP = 4000


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _pointer(text: str) -> str:
    """Return the fenced pointer-goal block (the line that starts the fence body)."""
    start = text.index(POINTER_START)
    end = text.index("```", start)
    return text[start:end].strip()


def _contract_section(text: str) -> str:
    start = text.index(CONTRACT_HEADING)
    after = text.find("\n## ", start + 1)
    return text[start:after if after != -1 else None]


# --- The template carries the rules, the forgers fill it ---------------------

@pytest.mark.parametrize("rule", RULES, ids=lambda r: r[:32])
def test_the_template_carries_each_contract_rule(rule: str) -> None:
    assert rule in _text(TEMPLATE), f"the template is missing ledger rule: {rule!r}"


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_the_boot_drill_finds_the_open_entry_behind_a_blocked_one() -> None:
    """A filter for "not done" stops at the first blocked entry in every
    session, so the run never sees the open work behind it (#416)."""
    program = re.search(r"`jq '([^']+)' <run-dir>/worklist\.json`", _text(TEMPLATE)).group(1)
    entries = [{"id": f"M{n}", "status": s} for n, s in enumerate(("done", "blocked", "in-progress", "todo"), 1)]
    out = subprocess.run(["jq", "-c", program], input=json.dumps(entries), capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == entries[2]


def test_bhag_takes_the_rules_and_the_drill_from_the_template() -> None:
    """/bhag names its two slots by the words around the text in the template.
    The words must still select exactly the drill and the eight rules."""
    bhag, template = _text(BHAG), _text(TEMPLATE)
    assert "\n<Ledger rules>\n" in bhag and "do the boot drill in `.bhag/`: <boot drill>." in bhag
    for anchor in ("after every compaction or crash:", "Rules:"):
        assert f'"{anchor}"' in bhag and template.count(anchor) == 1, anchor
    drill, rules = template.split("after every compaction or crash:")[1].split("Rules:")
    assert drill.strip() == f"{BOOT_DRILL}."
    rule_list = rules.strip().split("\n\n", 1)[0].splitlines()
    assert len(rule_list) == 8 and all(row.startswith("- ") for row in rule_list)


def test_every_slot_of_the_template_is_filled_by_a_forger() -> None:
    """A renamed slot would drop a forger's line from its briefs without a
    sound: the slot is deleted when the forger gives nothing under its name."""
    slots = set(re.findall(r"<forger: ([a-z ]+)>", _text(TEMPLATE))) - {"name"}
    given = {
        path: set(re.findall(r"^- ([a-z ]+): ", _text(path).split("slots of the template", 1)[1].split("\n\n", 1)[0], re.M))
        for path in (GOAL_MAKER, WHATS_NEXT)
    }
    assert given[GOAL_MAKER] == slots
    assert given[WHATS_NEXT] == {"context", "approach", "done", "next"}


@pytest.mark.parametrize("name", sorted(ALL))
def test_schema_names_exactly_the_five_fields(name: str) -> None:
    text = _text(ALL[name])
    for match in re.finditer(r"`\{id, [^}]*\}`", text):
        fields = tuple(f.strip() for f in match.group(0).strip("`{}").split(","))
        assert fields == FIELDS, f"{name} has a second ledger format: {match.group(0)}"


# --- Written once in /goal-maker, referenced by name elsewhere --------------

def test_goal_maker_defines_the_contract_once() -> None:
    text = _text(GOAL_MAKER)
    assert text.count(CONTRACT_HEADING) == 1
    section = _contract_section(text)
    for part in (SCHEMA, STATUSES, "~/.claude/jacked-templates/goal-brief.md"):
        assert part in section, f"Ledger contract section is missing: {part!r}"
    assert "<run-dir>/worklist.json" in section
    assert "<run-dir>/progress.md" in section


def test_contract_section_has_no_em_dash() -> None:
    assert "—" not in _contract_section(_text(GOAL_MAKER))


@pytest.mark.parametrize("name", sorted(REFERENCERS))
def test_referencers_name_the_contract_and_do_not_redefine_it(name: str) -> None:
    text = _text(REFERENCERS[name])
    assert f"{CONTRACT_NAME} (defined in /goal-maker)" in text
    assert CONTRACT_HEADING not in text


# --- The template emits the ledger and puts the drill in the pointer --------

def test_the_template_emits_one_entry_per_milestone() -> None:
    text = _text(TEMPLATE)
    assert ".claude/goals/<YYYYMMDD>-<slug>/worklist.json" in text
    assert ".claude/goals/<YYYYMMDD>-<slug>/progress.md" in text
    assert "one entry per milestone" in text


def test_pointer_carries_the_boot_drill() -> None:
    pointer = _pointer(_text(TEMPLATE))
    assert BOOT_DRILL in pointer
    assert ".claude/goals/<YYYYMMDD>-<slug>/" in pointer
    assert "—" not in pointer
    assert len(pointer.encode("utf-8")) < POINTER_CAP


def test_bhag_pointer_carries_the_boot_drill() -> None:
    pointer = _pointer(_text(BHAG))
    assert "run the boot drill in .bhag/: <boot drill>." in pointer
    assert "—" not in pointer
    assert len(pointer.replace("<boot drill>", BOOT_DRILL).encode("utf-8")) < POINTER_CAP


# --- /bhag keeps one format: the contract's -----------------------------------

def test_bhag_uses_the_contract_schema_not_a_second_format() -> None:
    text = _text(BHAG)
    assert ".bhag/worklist.json" in text
    assert "{id, cell" not in text
    assert "acceptance, status" not in text
    assert "pr}" not in text


# --- Every generated DONE condition agrees with the contract (H11) ---------

#: Phrases that demand every milestone pass, which a terminal blocked entry
#: can never meet.
_ALL_PASS = (
    "every milestone is built",
    "every milestone delivered",
    "per-milestone real-run proofs all pass",
    "every pasted verify item has been run with passing output",
    "while any milestone is unmet",
)


def _done_slots() -> list[str]:
    """The text that each forger puts at the end of the template's DONE line."""
    return [re.search(r"^- done: (.+)$", _text(path), re.M).group(1) for path in (GOAL_MAKER, WHATS_NEXT)]


@pytest.mark.parametrize("name", sorted(ALL))
def test_every_done_condition_allows_a_blocked_entry_with_a_reason(name: str) -> None:
    done_lines = [line for line in _text(ALL[name]).splitlines()
                  if "DONE when" in line or "DONE line becomes" in line]
    assert done_lines, f"{name} has no DONE condition"
    if name == "template":
        assert sum("<forger: done>" in line for line in done_lines) == 1
        done_lines = [line.replace("<forger: done>", slot) for line in done_lines for slot in _done_slots()]
    for line in done_lines:
        lowered = line.lower()
        for phrase in _ALL_PASS:
            assert phrase not in lowered, f"{name} DONE line demands {phrase!r}: {line[:120]}"
        assert "blocked with a reason" in lowered, f"{name} DONE line has no blocked rule: {line[:120]}"


# --- The Verify checklist agrees with the blocked terminal state (K10) -----

VERIFY_GLOBAL = (
    "The global gates (the test command and each applicable review gate) must ALL pass "
    "before you stop."
)
VERIFY_SCOPED = (
    "Each per-milestone item applies to a worklist entry that is done; a blocked entry "
    "carries its reason in evidence instead of a proof."
)
#: Verify phrases that demand a proof from every milestone, blocked ones included.
_VERIFY_ALL_MILESTONES = (
    "every milestone's behavior",
    "each milestone works when run for real",
    "all must pass before you stop:",
)


def _verify_section(text: str) -> str:
    """The Verify checklist of the forged brief: from its heading line to the DONE line."""
    start = text.index("\nVerify")
    end = text.index("DONE when", start)
    return text[start:end]


def test_the_verify_checklist_scopes_milestone_proofs_to_done_entries() -> None:
    section = _verify_section(_text(TEMPLATE))
    assert VERIFY_GLOBAL in section
    assert VERIFY_SCOPED in section
    lowered = section.lower()
    for phrase in _VERIFY_ALL_MILESTONES:
        assert phrase not in lowered, f"Verify demands {phrase!r} of every milestone"
    assert "—" not in section


def test_a_superseding_entry_can_reach_done() -> None:
    """A wrong verify is replaced, never edited: the new entry's verify is not
    in the brief, so rule 6 must exempt it (named in progress.md), or a
    milestone with a wrong verify could never reach done (the final-head
    review of #276pr)."""
    text = _text(TEMPLATE)
    assert "supersedes a wrong verify and that progress.md names as `<new id> supersedes <old id>`" in text
    assert "supersedes <old id>: <why" in text

