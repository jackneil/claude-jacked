"""A skill that reads a template "beside this file" gets that file from the install.

The defect (#510): Codex and Antigravity ran ``/whats-next`` and ``/bhag``
with no ``goal-brief.md`` in the skill folder, so both fell back to
``~/.claude/jacked-templates``, a folder that Antigravity's shell is refused.
No other test installs the shipped data and then follows a skill's own read:
the skill text and the installer each looked right alone.
"""

import re
from pathlib import Path

import pytest

import jacked
from jacked.antigravity import installer as agy
from jacked.codex import installer as codex
from jacked.codex._beside import BESIDE

DATA = Path(jacked.__file__).parent / "data"
READS = re.compile(r"`([^`/\\]+)` " + re.escape(BESIDE))


def _install_codex(tmp_path):
    summary = codex.install_codex(
        DATA, home=tmp_path / ".codex", agents_home=tmp_path / ".agents", version="0", now_iso="now",
    )
    return codex.agents_skills_dir(tmp_path / ".agents"), list(summary.preserved)


def _install_antigravity(tmp_path):
    summary = agy.install_for_antigravity(home=tmp_path, data_root=DATA)
    return agy._skills_target(tmp_path), list(summary.get("preserved") or [])


@pytest.mark.parametrize("install", [_install_codex, _install_antigravity], ids=["codex", "antigravity"])
def test_each_installed_skill_finds_the_template_it_reads_beside_itself(install, tmp_path):
    skills, _ = install(tmp_path)
    readers = {}
    for skill_md in sorted(skills.glob("*/SKILL.md")):
        for name in READS.findall(skill_md.read_text(encoding="utf-8")):
            readers[(skill_md.parent.name, name)] = skill_md.parent / name
    # The two shipped readers. An empty set would pass the loop below for nothing.
    assert {("whats-next", "goal-brief.md"), ("bhag", "goal-brief.md")} <= set(readers)
    for (skill, name), path in readers.items():
        shipped = (DATA / "templates" / name).read_text(encoding="utf-8")
        assert path.is_file(), f"{skill} reads {name} beside itself and the install wrote none"
        assert path.read_bytes() == shipped.encode("utf-8"), skill
    # The added file is part of the recorded hash: a second run sees its own
    # folder, not a folder that the user changed, and moves nothing aside.
    _, moved_aside = install(tmp_path)
    assert moved_aside == []
