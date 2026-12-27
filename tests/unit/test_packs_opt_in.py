"""Skill packs are optional, and no automatic step brings back a skill that the
user removed (#409).

The real ``jacked.packs`` and the bundled registry run against a temporary
home, through the CLI commands that a user and an upgrade run. The fake npx of
``tests/test_packs.py`` records each call, so a test can assert what jacked
asked the skills CLI to do: the real ``skills update`` re-adds a skill whose
upstream folder changed, also when the skill is no longer on disk.
"""
import json
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from rich.console import Console

import jacked.cli as cli
from jacked import packs
from jacked.pack_plan import packs_to_remove
from tests.test_packs import DATA_ROOT, _calls, skills_env  # noqa: F401 - fixture

MARKETING = packs.load_registry(DATA_ROOT)["marketing"]
ALL = set(MARKETING.skills)


@pytest.fixture
def box(skills_env, monkeypatch):  # noqa: F811 - the imported fixture
    """A temporary home, the fake npx, and a CLI that prints to a buffer."""
    home = skills_env.home
    (home / ".claude").mkdir()
    monkeypatch.setenv("JACKED_HOME", str(home))
    monkeypatch.setattr(cli, "_detect_codex_for_packs", lambda: False)
    monkeypatch.setattr(cli, "_run_install", lambda **k: set())
    monkeypatch.setattr(
        cli, "_warn_required_plugins_missing", lambda *a, **k: None, raising=False
    )

    def run(*args):
        buf = StringIO()
        monkeypatch.setattr(cli, "console", Console(file=buf, width=200, highlight=False))
        result = CliRunner().invoke(cli.main, list(args))
        assert result.exit_code == 0, result.output + buf.getvalue()
        return buf.getvalue()

    return SimpleNamespace(
        home=home, run=run, calls=lambda: _calls(skills_env),
        state=home / ".claude" / packs.STATE_PATH_NAME,
    )


def _seed(home: Path, installed, locked, source=MARKETING.source):
    """Put skills in a home as the skills CLI leaves them.

    Each *locked* skill has a lock entry and its copy in ~/.agents. Only an
    *installed* skill is in ~/.claude/skills: a locked one that is not there is
    a skill whose link the user deleted by hand.
    """
    for folder, names in ((".agents", locked), (".claude", installed)):
        for name in names:
            skill = home / folder / "skills" / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("seed\n", encoding="utf-8")
    if locked:
        lock = {"version": 3, "skills": {name: {"source": source} for name in locked}}
        (home / ".agents" / ".skill-lock.json").write_text(json.dumps(lock), encoding="utf-8")


def _on_disk(home: Path) -> set[str]:
    return {name for name in ALL if packs._skill_installed(home, name)}


def _asked(call) -> tuple[str, set[str]]:
    """The subcommand of one npx call, and the skills that it names."""
    return call[2], ALL & set(call)


def test_a_full_pack_with_no_decision_stays_and_is_updated(box):
    _seed(box.home, installed=ALL, locked=ALL)
    out = box.run("packs", "update")
    assert [_asked(call) for call in box.calls()] == [("update", ALL)]
    assert _on_disk(box.home) == ALL
    assert "Pack 'marketing': 28/28 skills installed" in out
    assert "left out" not in out
    assert not box.state.exists()


@pytest.mark.parametrize("locked", [ALL, {"ads"}], ids=["deleted-by-hand", "never-installed"])
def test_an_upgrade_adds_no_skill_to_a_pack_with_no_decision(box, locked):
    _seed(box.home, installed={"ads"}, locked=locked)
    out = box.run("packs", "update")
    assert [_asked(call) for call in box.calls()] == [("update", {"ads"})]
    assert _on_disk(box.home) == {"ads"}
    assert out.count("left out") == 1
    assert (
        "marketing: left out 27 skills that are not installed. "
        "Add them with: jacked packs enable marketing"
    ) in out
    assert not box.state.exists()


def test_a_broken_skill_folder_is_repaired_and_not_called_removed(box):
    _seed(box.home, installed=ALL - {"ads"}, locked=ALL)
    (box.home / ".claude" / "skills" / "ads").mkdir()
    out = box.run("packs", "update")
    assert [_asked(call) for call in box.calls()] == [("add", ALL)]
    assert "left out" not in out


def test_uninstall_takes_a_pack_whose_links_the_user_deleted(box, monkeypatch):
    """The copies in ~/.agents and the lock entries are still there, and other
    agents read them. A pack the user turned off was already removed."""
    import jacked.codex.installer as codex_installer

    registry = packs.load_registry(DATA_ROOT)
    _seed(box.home, installed=set(), locked=ALL)
    assert packs_to_remove(registry, box.home) == ["marketing"]
    packs.set_enabled(box.home, "marketing", False)
    assert packs_to_remove(registry, box.home) == []
    box.state.unlink()

    # The command itself must use that rule: the pack is off, so the old
    # "packs that are on" list would skip it.
    monkeypatch.setattr(
        codex_installer, "uninstall_codex", lambda *a, **k: {"removed": [], "skipped": []}
    )
    monkeypatch.setattr(cli, "_remove_chrome_devtools_mcp", lambda *a, **k: False)
    box.run("uninstall", "--yes")
    assert [_asked(call) for call in box.calls()] == [("remove", ALL)]


def test_a_fresh_install_adds_no_pack_and_records_no_decision(box):
    box.run("install", "--no-codex", "--no-antigravity")
    assert box.calls() == []
    assert _on_disk(box.home) == set()
    assert not box.state.exists()


def test_a_skill_that_never_landed_is_repaired_beside_a_removed_one(box):
    """A failed install leaves no lock entry: in a pack the user turned on,
    that gap is jacked's to repair."""
    packs.set_enabled(box.home, "marketing", True)
    _seed(box.home, installed=ALL - {"ads", "pricing"}, locked=ALL - {"ads"})
    out = box.run("packs", "update")
    assert [_asked(call) for call in box.calls()] == [("add", ALL - {"pricing"})]
    assert _on_disk(box.home) == ALL - {"pricing"}
    assert "marketing: left out 1 skill that is not installed. Add it with:" in out


@pytest.mark.parametrize(
    "args",
    [
        ("packs", "enable", "marketing"),
        ("install", "--no-codex", "--no-antigravity", "--packs", "marketing"),
    ],
    ids=["enable", "install-by-name"],
)
def test_asking_for_a_pack_by_name_restores_the_removed_skills(box, args):
    _seed(box.home, installed={"ads"}, locked=ALL)
    assert "left out" not in box.run(*args)
    assert _on_disk(box.home) == ALL


@pytest.mark.parametrize(
    "installed, lock_source, disabled, on",
    [
        ({"ads"}, MARKETING.source, False, True),
        ({"ads"}, None, False, False),
        ({"ads"}, "someone/else", False, False),
        (set(), MARKETING.source, False, False),
        ({"ads"}, MARKETING.source, True, False),
    ],
    ids=["from-the-pack", "the-users-own", "another-source", "every-link-deleted", "disabled"],
)
def test_only_an_installed_skill_from_the_pack_turns_it_on(
    tmp_path, installed, lock_source, disabled, on
):
    locked = {"ads"} if lock_source else set()
    _seed(tmp_path, installed=installed, locked=locked, source=lock_source)
    if disabled:
        packs.set_enabled(tmp_path, "marketing", False)
    assert packs.is_effectively_enabled(MARKETING, tmp_path) is on


def test_packs_list_says_that_an_installed_pack_is_on_without_a_decision(box):
    _seed(box.home, installed={"ads"}, locked=ALL)
    lines = box.run("packs", "list").splitlines()
    [marketing] = [line for line in lines if " marketing " in line]
    [design] = [line for line in lines if " design-extras " in line]
    assert "on (installed)" in marketing and "1/28" in marketing
    assert "off (opt-in)" in design
