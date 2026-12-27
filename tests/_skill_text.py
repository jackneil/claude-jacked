"""Read a shipped skill as the model gets it: SKILL.md and the reference files that its steps name."""

from __future__ import annotations

from pathlib import Path

SKILLS = Path(__file__).resolve().parents[1] / "jacked" / "data" / "skills"


def skill_text(name: str, refs: tuple[str, ...] | None = None) -> str:
    """Return SKILL.md of ``name``, then its ``references/*.md``: all of them, or only ``refs`` in that order.

    >>> skill_text("dcr").count("<!-- ENGINE -->")
    1
    >>> len(skill_text("dcr", ())) < len(skill_text("dcr", ("setup.md",))) < len(skill_text("dcr"))
    True
    """
    root = SKILLS / name
    names = refs if refs is not None else sorted(p.name for p in root.glob("references/*.md"))
    return "\n".join(p.read_text(encoding="utf-8") for p in (root / "SKILL.md", *(root / "references" / n for n in names)))
