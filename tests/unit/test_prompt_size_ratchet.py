"""Prompt size ratchet: no shipped skill core or command grows without a decision.

Claude Code attaches the whole ``SKILL.md`` of every skill a session invoked
again after each compaction, and a command's whole file enters the context on
each use. The text that a reference file holds is read once, when its step
needs it. So the size of a core is a cost that every long session pays again,
and nothing showed when one crept up: ``dcr/SKILL.md`` was 44,560 characters
before it was split.

BASELINE holds the character count of each core over LIMIT. The tests fail
in four conditions:

- A core is over LIMIT and is not in BASELINE.
- A core is larger than its BASELINE entry.
- A BASELINE entry is more than SLACK above the real size of its core.
- A BASELINE entry names a file that does not exist, or one at or under LIMIT.

To add text to a listed core, first move a block that only one step reads
into a file under ``references/`` and point at it. If the text must stay in
the core, raise the entry in the same change, so the reviewer sees the cost.
After you shrink a core, set its entry to the new count; remove the entry
when the core is at or under LIMIT.

The count is the number of characters of the file read as UTF-8 text.
"""

from __future__ import annotations

from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "jacked" / "data"
LIMIT = 12_000
SLACK = 500

# The character count of each core over LIMIT, sorted by path.
BASELINE: dict[str, int] = {
    "commands/benchmark.md": 17077,
    "commands/bhag.md": 16515,
    "commands/canary.md": 16419,
    "commands/cleanup.md": 30089,
    "commands/cso.md": 20665,
    "commands/goal-maker.md": 17860,
    "commands/jacked-setup.md": 57961,
    "commands/land-and-deploy.md": 15526,
    "commands/retro.md": 13384,
    "skills/animation-vocabulary/SKILL.md": 12965,
    "skills/apple-design/SKILL.md": 22631,
    "skills/claude-md-optimizer/SKILL.md": 16908,
    "skills/clone-website/SKILL.md": 31839,
    "skills/coverage-matrix/SKILL.md": 32173,
    "skills/dcr/SKILL.md": 19404,
    "skills/deploy-to-railway/SKILL.md": 14116,
    "skills/docs-sync/SKILL.md": 30861,
    "skills/emil-design-eng/SKILL.md": 27497,
    "skills/human-factors/SKILL.md": 30560,
    "skills/jack-it-up/SKILL.md": 17719,
    "skills/lockdown/SKILL.md": 77907,
    "skills/night-shift/SKILL.md": 29883,
    "skills/qa-video/SKILL.md": 15851,
    "skills/qa/SKILL.md": 25889,
    "skills/recursive-10-10-product-hardening/SKILL.md": 23601,
    "skills/release/SKILL.md": 13647,
    "skills/show-me/SKILL.md": 12514,
    "skills/swarm-research/SKILL.md": 19967,
    "skills/test-diet/SKILL.md": 19251,
    "skills/ux/SKILL.md": 49803,
    "skills/whats-next/SKILL.md": 27963,
}


def _sizes() -> dict[str, int]:
    """The character count of each shipped skill core and command, by path under ``jacked/data``."""
    paths = [*DATA.glob("skills/*/SKILL.md"), *DATA.glob("commands/*.md")]
    return {path.relative_to(DATA).as_posix(): len(path.read_text(encoding="utf-8")) for path in paths}


def test_no_core_grows_past_its_entry_or_past_the_limit_unlisted():
    grown = {
        name: (size, BASELINE.get(name, LIMIT))
        for name, size in _sizes().items()
        if size > BASELINE.get(name, LIMIT)
    }
    assert not grown, f"(size, allowed) of each core that grew; move text to references/ first: {grown}"


def test_every_entry_names_a_core_that_is_still_that_large():
    sizes = _sizes()
    stale = {
        name: (entry, sizes.get(name))
        for name, entry in BASELINE.items()
        if name not in sizes or sizes[name] <= LIMIT or entry - sizes[name] > SLACK
    }
    assert not stale, f"(entry, real size) of each stale entry; lower or remove it: {stale}"
    assert list(BASELINE) == sorted(BASELINE)
