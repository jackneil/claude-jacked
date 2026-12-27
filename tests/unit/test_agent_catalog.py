"""jacked installs the agents it dispatches, plus the ones the user turns on (#405i).

The rules of the set are doctests in ``jacked/agent_catalog.py``. These tests
hold the contracts at the boundaries: the install and uninstall commands, the
`jacked agents` commands, the dashboard toggle and the shipped files. The Codex
and Antigravity installers have theirs in their own test files.
"""

import asyncio
import json
import re
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from jacked import agent_catalog as cat
from jacked import install_manifest as mani
from tests._platform import requires_symlinks

SHIPPED = {src.name: src for src in cat.shipped_files(cat.DATA_ROOT)}
CORE = {f"{name}.md" for name in cat.CORE_AGENTS}
OPTIONAL = set(SHIPPED) - CORE


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A jacked home with nothing in it. The guardrails templates go to
    Path.home() and not to $JACKED_HOME, so their step is a stub."""
    from jacked import guardrails

    monkeypatch.setenv("JACKED_HOME", str(tmp_path))
    monkeypatch.setattr(guardrails, "deploy_templates", lambda force=False: {"guardrails": [], "hooks": []})
    return tmp_path


def _run(*args):
    from jacked.cli import main

    result = CliRunner().invoke(main, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _install():
    return _run("install", "--no-tray", "--no-codex", "--no-antigravity", "--no-rules", "--no-packs")


def _agents(home) -> Path:
    return home / ".claude" / "agents"


def _installed(home) -> set:
    return {f.name for f in _agents(home).glob("*.md")}


def _old_install(home) -> None:
    """All ten agents as an older jacked wrote them. The bytes are not the bytes
    of the present source, so only the manifest proves that they are jacked's."""
    _agents(home).mkdir(parents=True)
    for name in SHIPPED:
        (_agents(home) / name).write_bytes(f"the old text of {name}\n".encode())
    hashes = {name: mani._sha256_file(_agents(home) / name) for name in SHIPPED}
    mani.write(home / ".claude" / "jacked-manifest.json", "0.100.0", {"agents": hashes}, "then")


def _manifest_agents(home) -> set:
    manifest = json.loads((home / ".claude" / "jacked-manifest.json").read_text(encoding="utf-8"))
    return set(manifest["artifacts"]["agents"])


def test_an_upgrade_removes_the_unmodified_optional_agents(home):
    _old_install(home)

    output = _install()

    assert _installed(home) == CORE == _manifest_agents(home)
    for name in CORE:
        assert (_agents(home) / name).read_bytes() == SHIPPED[name].read_bytes()
    (line,) = [row for row in output.splitlines() if "that nothing dispatches" in row]
    assert "Removed 8 optional agents" in line and "jacked agents enable <name>" in line
    assert all(Path(name).stem in line for name in OPTIONAL)
    assert "in place" not in output  # the summary must not also say that they are still there
    record = json.loads((home / ".claude" / "jacked-last-install.json").read_text(encoding="utf-8"))
    assert set(record["changes"]["agents"]["removed"]) == OPTIONAL  # the dashboard shows this record


def test_an_edited_optional_agent_is_the_users_from_then_on(home):
    _old_install(home)
    mine = _agents(home) / "readme-maintainer.md"
    mine.write_bytes(b"my own version\n")

    first, second = _install(), _install()

    (line,) = [row for row in first.splitlines() if "cannot confirm as its own copy" in row]
    assert "readme-maintainer" in line
    assert "readme-maintainer" not in second  # said once, not on each install
    _run("uninstall", "--yes")
    assert mine.read_bytes() == b"my own version\n"
    assert _installed(home) == {mine.name}
    assert not (home / ".claude" / "jacked-backups").exists()


def test_a_choice_survives_the_next_install_and_uninstall_removes_all(home):
    _install()
    assert _installed(home) == CORE  # a fresh install

    _run("agents", "enable", "readme-maintainer")
    _run("agents", "disable", "pr-workflow-checker")
    wanted = {"double-check-reviewer.md", "readme-maintainer.md"}
    assert _installed(home) == wanted  # at once, not on the next install

    _install()
    assert _installed(home) == wanted

    _run("uninstall", "--yes")
    assert _installed(home) == set()
    assert not (home / ".claude" / cat.STATE_PATH_NAME).exists()


def test_the_list_shows_the_kind_the_state_and_the_copy(home):
    cat.switch(home, cat.DATA_ROOT, "readme-maintainer", True)
    _agents(home).joinpath("issue-pr-coordinator.md").write_text("mine\n", encoding="utf-8")

    rows = {line.split()[1]: line for line in _run("agents", "list").splitlines() if "-" in line and line.split()[1:]}

    assert "optional" in rows["readme-maintainer"] and " on " in rows["readme-maintainer"]
    assert "your own copy" in rows["issue-pr-coordinator"] and " off " in rows["issue-pr-coordinator"]
    assert "core" in rows["pr-workflow-checker"] and " no " in rows["pr-workflow-checker"]


def test_an_unknown_name_is_refused_and_not_recorded(home):
    from jacked.cli import main

    result = CliRunner().invoke(main, ["agents", "enable", "no-such-agent"])
    assert result.exit_code == 1
    assert "readme-maintainer" in result.output.replace("\n", "")  # the names that do exist
    assert not (home / ".claude" / cat.STATE_PATH_NAME).exists()


@pytest.mark.parametrize("enabled", [True, False])
def test_a_switch_never_destroys_the_users_own_copy(home, enabled):
    target = _agents(home) / "readme-maintainer.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"my own version\n")

    backup = cat.switch(home, cat.DATA_ROOT, "readme-maintainer", enabled)

    assert backup.read_bytes() == b"my own version\n"
    assert backup.parent == home / ".claude" / "jacked-backups" / "agents"
    assert target.exists() is enabled


def test_a_locked_copy_is_removed_by_the_next_install(home, monkeypatch):
    """The manifest keeps the record of a copy that could not be deleted. With
    no record, the next install would take the old text for the user's own."""
    _old_install(home)
    prior = mani.load(home / ".claude" / "jacked-manifest.json")
    current = mani.hash_source(cat.DATA_ROOT)
    with monkeypatch.context() as locked:
        real = Path.unlink

        def refuse(self, *args, **kwargs):
            if self.name == "readme-maintainer.md":
                raise PermissionError(13, "in use")
            return real(self, *args, **kwargs)

        locked.setattr(Path, "unlink", refuse)
        assert cat.retire_unwanted(home, cat.DATA_ROOT, prior, current).failed == ["readme-maintainer"]

    after = cat.retire_unwanted(home, cat.DATA_ROOT, {"artifacts": current}, mani.hash_source(cat.DATA_ROOT))
    assert after.removed == ["readme-maintainer"]


@requires_symlinks
def test_only_a_link_into_the_package_counts_as_jackeds(tmp_path):
    """An editable install links each agent to a checkout, and that checkout can
    be a different one from the package that runs. A link of the user's own to
    a dotfiles copy stays. A linked agents folder must not lose its source."""
    checkout = tmp_path / "other" / "jacked" / "data" / "agents"
    dotfiles = tmp_path / "dotfiles"
    for folder in (checkout, dotfiles):
        folder.mkdir(parents=True)
    (checkout / "readme-maintainer.md").write_text("another commit\n", encoding="utf-8")
    (dotfiles / "issue-pr-coordinator.md").write_text("mine\n", encoding="utf-8")
    home = tmp_path / "home"
    _agents(home).mkdir(parents=True)
    (_agents(home) / "readme-maintainer.md").symlink_to(checkout / "readme-maintainer.md")
    (_agents(home) / "issue-pr-coordinator.md").symlink_to(dotfiles / "issue-pr-coordinator.md")

    cat.retire_unwanted(home, cat.DATA_ROOT, None, {})

    assert _installed(home) == {"issue-pr-coordinator.md"}
    assert (checkout / "readme-maintainer.md").is_file()

    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    (data / "agents" / "optional-one.md").write_text("source\n", encoding="utf-8")
    linked = tmp_path / "linked"
    (linked / ".claude").mkdir(parents=True)
    _agents(linked).symlink_to(data / "agents", target_is_directory=True)
    cat.retire_unwanted(linked, data, None, {})
    cat.uninstall_agents(linked, data, None)
    assert (data / "agents" / "optional-one.md").is_file()


def test_the_dashboard_toggle_records_the_choice(tmp_path, monkeypatch):
    from jacked.api.routes import features

    monkeypatch.setattr(features, "CLAUDE_DIR", tmp_path / ".claude")

    def toggle(name, enabled):
        body = features.FeatureToggleRequest(enabled=enabled)
        return asyncio.run(features.toggle_feature("agents", name, body, request=None))

    assert toggle("readme-maintainer", True) == {
        "name": "readme-maintainer", "category": "agents", "enabled": True,
    }
    assert _installed(tmp_path) == {"readme-maintainer.md"}
    toggle("double-check-reviewer", False)
    # What the next install writes:
    names = {src.stem for src in cat.wanted_files(cat.DATA_ROOT, tmp_path)}
    assert names == {"pr-workflow-checker", "readme-maintainer"}


def _description(src: Path) -> str:
    return yaml.safe_load(src.read_text(encoding="utf-8").split("\n---", 1)[0])["description"]


def test_each_agent_description_is_short():
    """Claude Code sends the description of each installed agent with every
    request, and no budget caps that list."""
    assert {name: len(_description(src)) for name, src in SHIPPED.items() if len(_description(src)) > 450} == {}


def test_the_core_names_are_shipped_and_the_reference_table_agrees():
    """A core name with no file would install nothing and say nothing."""
    text = (cat.DATA_ROOT / "rules" / "jacked-reference.md").read_text(encoding="utf-8")
    table = dict(re.findall(r"^\| ([a-z-]+) \| (core|optional)\b", text, flags=re.MULTILINE))
    assert {f"{name}.md" for name, kind in table.items() if kind == "core"} == CORE
    assert {f"{name}.md" for name in table} == set(SHIPPED)
