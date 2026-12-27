"""A skill and the references/ folder beside it must name the same files.

A step that points at a missing file loses that whole procedure without an
error, and a reference file that nothing names is never read (#407). A core
may name a file through another reference, so the whole skill is read.
"""

import re
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2] / "jacked" / "data" / "skills"


def test_every_reference_pointer_and_every_reference_file_match():
    mismatched = {}
    checked = 0
    for skill in sorted(SKILLS.glob("*/SKILL.md")):
        references = sorted(skill.parent.glob("references/*.md"))
        text = "".join(path.read_text(encoding="utf-8") for path in [skill, *references])
        named = set(re.findall(r"references/([\w.-]+\.md)", text))
        shipped = {path.name for path in references}
        checked += bool(shipped)
        if named != shipped:
            mismatched[skill.parent.name] = sorted(named ^ shipped)
    assert checked, "no shipped skill has a references/ folder"
    assert mismatched == {}
