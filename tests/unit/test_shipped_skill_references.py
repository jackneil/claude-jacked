"""A SKILL.md and the references/ folder beside it must name the same files.

A core that points at a missing file loses that whole procedure without an
error, and a reference file that no core names is never read (#407).
"""

import re
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2] / "jacked" / "data" / "skills"


def test_every_reference_pointer_and_every_reference_file_match():
    mismatched = {}
    checked = 0
    for skill in sorted(SKILLS.glob("*/SKILL.md")):
        named = set(re.findall(r"references/([\w.-]+\.md)", skill.read_text(encoding="utf-8")))
        shipped = {path.name for path in skill.parent.glob("references/*.md")}
        checked += bool(shipped)
        if named != shipped:
            mismatched[skill.parent.name] = sorted(named ^ shipped)
    assert checked, "no shipped skill has a references/ folder"
    assert mismatched == {}
