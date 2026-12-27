"""A shipped description must fit the cap that jacked itself recommends.

``jacked skills listing --apply`` can set ``skillListingMaxDescChars`` to
``RECOMMEND_FALLBACK_MAX_DESC``. Claude Code then cuts every longer entry. That
cut 24 of jacked's own descriptions, and several lost the "not X, use /Y"
clause at the end (#408). A long description also takes room in a listing that is
over its budget on a machine with many skills, so other skills lose theirs.
"""

from pathlib import Path

from jacked import skill_listing as sl

DATA = Path(__file__).resolve().parents[2] / "jacked" / "data"


def _listed_lengths() -> dict[str, int]:
    """The length Claude Code lists for each shipped skill and command.

    Built by the listing module's own entry rule, so a change to what it lists
    or how it measures changes this test with it. An entry that only the user
    can start is not in the listing, so it has no length here.
    """
    inv = sl.Inventory()
    for path in sorted([*DATA.glob("skills/*/SKILL.md"), *DATA.glob("commands/*.md")]):
        fm, err = sl._read_entry_file(path)
        sl._make_entry(
            inv, name=path.relative_to(DATA).as_posix(), path=path, fm=fm, err=err,
            source="jacked", group="jacked", group_label="jacked", overrides=None,
        )
    return {entry.name: entry.desc_len for entry in inv.entries}


def test_every_listed_description_fits_the_recommended_cap():
    lengths = _listed_lengths()
    assert len(lengths) > 40
    too_long = {name: size for name, size in lengths.items() if size > sl.RECOMMEND_FALLBACK_MAX_DESC}
    assert too_long == {}
