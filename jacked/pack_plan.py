"""What an automatic refresh does with a skill pack that is on.

`jacked install`, `jacked packs update` and every upgrade share one step
(``cli._run_packs_phase``). For each pack, this module decides which skills
that step leaves out, and whether the rest is updated in place or installed.

A skill that is missing while the skills CLI lockfile still names this pack as
its source was installed from the pack, and then the user removed it. An
automatic step never brings it back. The plan carries the pack WITHOUT those
skills, so the operations in ``jacked.packs`` never see them: the repair pass
of ``update_packs`` cannot reinstall them, and ``skills update`` does not name
them. That last part matters. The pinned skills CLI updates from its lockfile
and never looks at the disk: it runs ``add`` again for each skill whose
upstream folder changed, and so brings back a skill that the user removed.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from jacked import packs


@dataclass(frozen=True)
class PackPlan:
    pack: packs.Pack           # the pack without the skills the user removed
    total: int                 # the number of skills in the whole pack
    left_out: tuple[str, ...]  # the skills the user removed
    refresh: bool              # True: update in place; False: install

    def left_out_note(self) -> str:
        """The line that names what the step left out, and how to undo that.

        >>> pack = packs.Pack("marketing", "", "", "a/b", "", ())
        >>> PackPlan(pack, 28, ("ads", "seo"), True).left_out_note()
        'marketing: left out 2 skills you removed. Bring them back with: jacked packs enable marketing'
        >>> PackPlan(pack, 28, ("ads",), True).left_out_note()
        'marketing: left out 1 skill you removed. Bring it back with: jacked packs enable marketing'
        """
        count = len(self.left_out)
        skills, them = ("skill", "it") if count == 1 else ("skills", "them")
        return (
            f"{self.pack.name}: left out {count} {skills} you removed. "
            f"Bring {them} back with: jacked packs enable {self.pack.name}"
        )


def plan_pack(pack: packs.Pack, home: Path, *, restore: bool = False) -> PackPlan:
    """Plan one pack from what is on disk and in the skills CLI lockfile.

    ``restore`` is for a pack that the user asked for by name in this run: it
    leaves nothing out. A pack goes to install when a skill never landed, or
    when a same-named skill of another owner shadows one: there the collision
    guard names the shadow, and an update would silently skip it.
    """
    rows = packs.pack_status(pack, home)["skills"]
    left_out = () if restore else tuple(
        row["name"] for row in rows if not row["installed"] and row["source_ok"] is True
    )
    kept = [row for row in rows if row["name"] not in left_out]
    return PackPlan(
        pack=replace(pack, skills=tuple(row["name"] for row in kept)),
        total=len(pack.skills),
        left_out=left_out,
        refresh=bool(rows) and all(
            row["installed"] and row["source_ok"] is True for row in kept
        ),
    )
