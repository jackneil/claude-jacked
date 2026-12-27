"""/jacked-setup names its targets in several places, and they must agree (#474).

A target that is on the menu but not in the Step 4 check for existing files is
written over the user's own file without a question.
"""

import re
from pathlib import Path

SETUP = Path(__file__).resolve().parents[2] / "jacked" / "data" / "commands" / "jacked-setup.md"


def test_every_target_on_the_menu_is_checked_before_it_is_written():
    text = SETUP.read_text(encoding="utf-8")
    step1, rest = text.split("## Step 1: Parse Argument\n", 1)[1].split("\n## Step 2:", 1)
    menu = set(re.findall(r"^\| `([\w-]+)` \|", step1, re.M))
    assert "verify" in menu

    (refusal,) = [line for line in step1.splitlines() if "Unknown target. Valid options" in line]
    assert set(re.findall(r"`([\w-]+)`", refusal)) == menu

    step4 = rest.split("## Step 4: Check for Existing Local Files\n", 1)[1]
    listing = next(line for line in step4.splitlines() if line.startswith("ls .claude/skills/"))
    # security drafts SECURITY.md and has its own check, below.
    assert set(re.findall(r"\.claude/skills/([\w-]+)/SKILL\.md", listing)) == menu - {"all", "security"}


def test_the_security_draft_looks_where_cso_reads():
    """A place that /cso reads and the draft target does not check gets a second,
    conflicting SECURITY.md (#475)."""
    places = re.compile(r"^ls (.*SECURITY\.md.*) 2>/dev/null$", re.M)
    (read,) = places.findall((SETUP.parent / "cso.md").read_text(encoding="utf-8"))
    (checked,) = places.findall(SETUP.read_text(encoding="utf-8"))
    assert set(read.split()) == set(checked.split())
