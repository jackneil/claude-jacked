"""The counts of shipped commands, skills and agents that the README and the reference give are the counts of the tree.

Each count comes from ``jacked/data``: a skill is a folder with a ``SKILL.md``, a command is a ``.md`` file of
``commands/``, an agent is a ``.md`` file of ``agents/``, and ``CORE_AGENTS`` holds the agents that a plain
install writes. So a branch that adds a skill, or a rebase onto one, fails
here until each sentence of the README and the reference gives the new count. The counts of the marketing pack and
of the release history are other numbers, and no pattern here reads them.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from jacked.agent_catalog import CORE_AGENTS

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "jacked" / "data"
README = ROOT / "README.md"
REFERENCE = DATA / "rules" / "jacked-reference.md"


def _counts() -> dict[str, int]:
    skills = len(list((DATA / "skills").glob("*/SKILL.md")))
    commands = len(list((DATA / "commands").glob("*.md")))
    agents = len(list((DATA / "agents").glob("*.md")))
    return {"skills": skills, "commands": commands, "agents": agents, "slash": skills + commands,
            "core": len(CORE_AGENTS), "optional": agents - len(CORE_AGENTS)}


#: (file, pattern, the count of each group). Each pattern reads one sentence shape; each must match.
SENTENCES = [
    (README, r"(\d+) curated slash commands, (\d+) skills, and (\d+) review agents", ("commands", "skills", "core")),
    (README, r"(\d+) battle-tested slash commands, (\d+) skills, and (\d+) review agents",
     ("commands", "skills", "core")),
    (README, r"\*\*(\d+) Code Reviewers\*\* \((\d+) installed, (\d+) optional\)", ("agents", "core", "optional")),
    (README, r"so all (\d+) answer to a `/name`", ("slash",)),
    (README, r"Includes all (\d+) commands, (\d+) skills, and (\d+) agents", ("commands", "skills", "agents")),
    (README, r"any of the (\d+) built-in code reviewers, (\d+) slash commands, and (\d+) skills",
     ("agents", "commands", "skills")),
    (README, r"Enable or disable any of the (\d+) slash commands\.", ("commands",)),
    (README, r"\| \*\*(\d+) Skills\*\* \|", ("skills",)),
    (README, r"`jacked install` ships (\d+) skills:", ("skills",)),
    (README, r"That deploys (\d+) slash commands, (\d+) skills, and (\d+) review agents", ("commands", "skills", "core")),
    (REFERENCE, r"Slash commands \((\d+) total", ("commands",)),
    (REFERENCE, r"Skills \((\d+) total", ("skills",)),
    (REFERENCE, r"Smart Reviewers \((\d+) agents: (\d+) core, (\d+) optional\)", ("agents", "core", "optional")),
]


@pytest.mark.parametrize("path, pattern, groups", SENTENCES, ids=[f"{p.name}:{g}" for p, _, g in SENTENCES])
def test_each_count_sentence_gives_the_count_of_the_tree(path, pattern, groups):
    counts = _counts()
    found = re.findall(pattern, path.read_text(encoding="utf-8"))
    assert found, f"{path.name} has no sentence {pattern!r}: write the count sentence again, or change this pin"
    for match in found:
        values = (match,) if isinstance(match, str) else match
        assert {name: int(value) for name, value in zip(groups, values)} == {name: counts[name] for name in groups}
