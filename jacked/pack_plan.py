"""What an automatic refresh does with a skill pack that is on.

`jacked install`, `jacked packs update` and every upgrade share one step
(``cli._run_packs_phase``). For each pack, this module decides which skills
that step leaves out, and whether the rest is updated in place or installed.

The step never adds a skill that nobody asked for. A skill stays out when its
``~/.claude/skills`` entry is gone and one of these holds:

- the skills CLI lockfile still names this pack as its source: it was installed
  from the pack, and then the user deleted it;
- the pack is on only because some of its skills are installed, with no
  recorded decision: the user never asked for the rest.

An entry that is present but broken (a dangling link, an update that was cut
off) is the step's own to repair, so it stays in the plan.

The plan carries the pack WITHOUT the skills left out, so the operations in
``jacked.packs`` never see them: the repair pass of ``update_packs`` cannot
reinstall them, and ``skills update`` does not name them. That last part
matters. The pinned skills CLI updates from its lockfile and never looks at the
disk: it runs ``add`` again for each skill whose upstream folder changed, and
so brings back a skill that the user removed.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from jacked import packs


@dataclass(frozen=True)
class PackPlan:
    pack: packs.Pack           # the pack without the skills left out
    total: int                 # the number of skills in the whole pack
    left_out: tuple[str, ...]  # the skills the step does not install
    refresh: bool              # True: update in place; False: install

    def left_out_note(self) -> str:
        """The line that names what the step left out, and how to undo that.

        >>> pack = packs.Pack("marketing", "", "", "a/b", "", ())
        >>> PackPlan(pack, 28, ("ads", "seo"), True).left_out_note()
        'marketing: left out 2 skills that are not installed. Add them with: jacked packs enable marketing'
        >>> PackPlan(pack, 28, ("ads",), True).left_out_note()
        'marketing: left out 1 skill that is not installed. Add it with: jacked packs enable marketing'
        """
        count = len(self.left_out)
        skills, them = ("skill that is", "it") if count == 1 else ("skills that are", "them")
        return (
            f"{self.pack.name}: left out {count} {skills} not installed. "
            f"Add {them} with: jacked packs enable {self.pack.name}"
        )


def plan_pack(pack: packs.Pack, home: Path, *, restore: bool = False) -> PackPlan:
    """Plan one pack from what is on disk and in the skills CLI lockfile.

    ``restore`` is for a pack that the user asked for by name in this run: it
    leaves nothing out. A pack goes to install when a skill it keeps is missing
    or broken, or when a same-named skill of another owner shadows one: there
    the collision guard names the shadow, and an update would silently skip it.
    """
    rows = packs.pack_status(pack, home)["skills"]
    asked_for = pack.default or packs.pack_state(home, pack.name) == "enabled"
    skills_dir = Path(home) / ".claude" / "skills"

    def stays_out(row: dict) -> bool:
        if restore or row["installed"] or packs._lexists(skills_dir / row["name"]):
            return False
        return row["source_ok"] is True or not asked_for

    left_out = tuple(row["name"] for row in rows if stays_out(row))
    kept = [row for row in rows if row["name"] not in left_out]
    return PackPlan(
        pack=replace(pack, skills=tuple(row["name"] for row in kept)),
        total=len(pack.skills),
        left_out=left_out,
        refresh=bool(rows) and all(
            row["installed"] and row["source_ok"] is True for row in kept
        ),
    )


def packs_to_remove(registry: dict[str, packs.Pack], home: Path) -> list[str]:
    """The packs whose skills `jacked uninstall` removes, sorted.

    Every pack that is on, and every pack with a skill that the lockfile traces
    to it: a user who deleted every link of a pack still has its copies in
    ``~/.agents`` and its lock entries, and other agents still read them. A
    pack that the user turned off is skipped: `jacked packs disable` already
    removed its skills.
    """
    lock = packs.read_lockfile(home)
    locked = lock.get("skills", {}) if isinstance(lock, dict) else {}

    def has_own_skill(pack: packs.Pack) -> bool:
        return any(
            isinstance(locked.get(name), dict) and locked[name].get("source") == pack.source
            for name in pack.skills
        )

    traced = {
        name for name, pack in registry.items()
        if packs.pack_state(home, name) != "disabled" and has_own_skill(pack)
    }
    return sorted(traced | set(packs.effective_enabled_pack_names(home, registry)))
