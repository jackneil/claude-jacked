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
    (line,) = [row for row in output.splitlines() if "that no jacked command uses" in row]
    assert "Removed 8 optional agents" in line and "jacked agents enable <name>" in line
    assert all(Path(name).stem in line for name in OPTIONAL)
    assert "in place" not in output  # the summary must not also say that they are still there
    record = json.loads((home / ".claude" / "jacked-last-install.json").read_text(encoding="utf-8"))
    assert set(record["changes"]["agents"]["removed"]) == OPTIONAL  # the dashboard shows this record
    assert record["retired_agents"]["notes"] == ["Turn one back on: jacked agents enable <name>"]


def test_an_edited_optional_agent_is_the_users_from_then_on(home):
    _old_install(home)
    mine = _agents(home) / "readme-maintainer.md"
    mine.write_bytes(b"my own version\n")

    first = _install()
    record = json.loads((home / ".claude" / "jacked-last-install.json").read_text(encoding="utf-8"))
    second = _install()

    (line,) = [row for row in first.splitlines() if "cannot confirm as its own copy" in row]
    assert "readme-maintainer" in line
    assert record["retired_agents"]["kept"] == ["readme-maintainer"]
    assert line == f"[!] {record['retired_agents']['notes'][-1]}"  # the dashboard says it in the same words
    assert "readme-maintainer" not in second  # said once, not on each install
    _run("uninstall", "--yes")
    assert mine.read_bytes() == b"my own version\n"
    assert _installed(home) == {mine.name}
    assert not (home / ".claude" / "jacked-backups").exists()


def test_a_choice_survives_the_next_install_and_uninstall_removes_all(home):
    _install()
    assert _installed(home) == CORE  # a fresh install

    _run("agents", "enable", "readme-maintainer")
    warning = "[!] /pr and /jack-it-up use this agent and will not find it. Turn it back on: jacked agents enable "
    assert warning + "pr-workflow-checker" in _run("agents", "disable", "pr-workflow-checker").splitlines()
    wanted = {"double-check-reviewer.md", "readme-maintainer.md"}
    assert _installed(home) == wanted  # at once, not on the next install

    _install()
    assert _installed(home) == wanted

    _run("uninstall", "--yes")
    assert _installed(home) == set()
    assert not (home / ".claude" / cat.STATE_PATH_NAME).exists()


def test_a_damaged_choices_file_removes_no_agent(home):
    """The default set in place of the lost choices deleted each optional agent
    that the user had turned on. The copies keep their record, so an install
    after the repair still knows them as jacked's."""
    _old_install(home)
    state = home / ".claude" / cat.STATE_PATH_NAME
    state.write_text("[damaged", encoding="utf-8")

    output = _install()

    assert _installed(home) == set(SHIPPED) == _manifest_agents(home)
    assert ("[!] ~/.claude/jacked-agents.json is damaged, so no agent was removed. "
            "Fix or delete the file, then run jacked install.") in output.splitlines()
    state.unlink()
    _install()
    assert _installed(home) == CORE


def test_a_switch_refuses_a_damaged_choices_file_and_moves_nothing(home):
    """A new file in its place would lose each choice that is still readable by eye."""
    from jacked.cli import main

    state = home / ".claude" / cat.STATE_PATH_NAME
    mine = _agents(home) / "readme-maintainer.md"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"my own version\n")
    state.write_text("[]", encoding="utf-8")

    result = CliRunner().invoke(main, ["agents", "enable", "readme-maintainer"])

    assert result.exit_code == 1
    assert result.output.strip() == (
        "[FAIL] Could not change the readme-maintainer agent: ~/.claude/jacked-agents.json is damaged. "
        "Fix or delete the file. Run the command again.")
    assert state.read_text(encoding="utf-8") == "[]"
    assert mine.read_bytes() == b"my own version\n"


def test_an_uninstall_leaves_the_users_own_agent_at_a_shipped_name(home):
    """`uninstall_agents` left the file, and then the prune of the whole
    manifest moved it to the backups because the manifest still listed the name."""
    _install()
    _run("agents", "disable", "pr-workflow-checker")
    mine = _agents(home) / "pr-workflow-checker.md"
    mine.write_bytes(b"my own version\n")

    _run("uninstall", "--yes")

    assert mine.read_bytes() == b"my own version\n"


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


def test_a_switch_that_cannot_move_the_users_copy_records_nothing(home, monkeypatch):
    """With "enabled" on record, the next `install --force` overwrote the file."""
    mine = _agents(home) / "readme-maintainer.md"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"my own version\n")

    def refuse(*args):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(mani, "_move_aside_flat", refuse)
    with pytest.raises(PermissionError):
        cat.switch(home, cat.DATA_ROOT, "readme-maintainer", True)

    assert mine.read_bytes() == b"my own version\n"
    assert not (home / ".claude" / cat.STATE_PATH_NAME).exists()


def test_a_switch_that_fails_later_says_where_the_users_copy_went(home, monkeypatch):
    """The file is gone from ~/.claude/agents, and only this error can name its new place."""
    from jacked import cli
    from jacked.api.routes import features

    def refuse(*args):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(cli, "_link_or_copy", refuse)
    monkeypatch.setattr(features, "CLAUDE_DIR", home / ".claude")
    for name in ("readme-maintainer", "issue-pr-coordinator"):
        _agents(home).mkdir(parents=True, exist_ok=True)
        (_agents(home) / f"{name}.md").write_bytes(b"my own version\n")

    printed = CliRunner().invoke(cli.main, ["agents", "enable", "readme-maintainer"]).output
    body = features.FeatureToggleRequest(enabled=True)
    response = asyncio.run(features.toggle_feature("agents", "issue-pr-coordinator", body, request=None))
    shown = json.loads(response.body)["error"]["message"]

    for text, name in ((printed, "readme-maintainer"), (shown, "issue-pr-coordinator")):
        (backup,) = (home / ".claude" / "jacked-backups" / "agents").glob(f"{name}-*.md")
        assert f"Could not change the {name} agent: Permission denied. Your own copy is now at {backup}." in text


def test_a_copy_from_a_switch_stays_jackeds_after_the_source_changes(tmp_path, monkeypatch):
    """The record of the copy is the only proof once an upgrade changed the
    packaged file. Without it, `disable` takes jacked's copy for the user's."""
    from jacked import cli

    monkeypatch.setattr(cli, "_is_editable_install", lambda: False)  # a link would follow the source
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    src = data / "agents" / "optional-one.md"
    src.write_text("first text\n", encoding="utf-8")
    mani.write(tmp_path / ".claude" / "jacked-manifest.json", "1", {"agents": {}}, "then")

    cat.switch(tmp_path, data, src.stem, True)
    src.write_text("second text\n", encoding="utf-8")

    assert cat.switch(tmp_path, data, src.stem, False) is None
    assert _installed(tmp_path) == set()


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
    for enabled in (True, False):
        assert cat.switch(linked, data, "optional-one", enabled) is None
    cat.uninstall_agents(linked, data, None)
    assert (data / "agents" / "optional-one.md").read_text(encoding="utf-8") == "source\n"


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
    (_agents(tmp_path) / "double-check-reviewer.md").write_bytes(b"my own version\n")
    answer = toggle("double-check-reviewer", False)
    assert Path(answer["preserved_backup"]).read_bytes() == b"my own version\n"
    assert answer["warning"] == ("/dcr and /dc use this agent and will not find it. "
                                 "Turn it back on: jacked agents enable double-check-reviewer")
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


def test_core_agents_names_each_agent_that_a_command_dispatches():
    """A command that starts to use an optional agent does not find it on a
    default install. A command missing from CORE_AGENTS is missing from the
    warning that `disable` prints."""
    used: dict[str, set] = {}
    files = [*(cat.DATA_ROOT / "commands").rglob("*.md"), *(cat.DATA_ROOT / "skills").rglob("*.md")]
    for path in files:
        folder, first = path.relative_to(cat.DATA_ROOT).parts[:2]
        command = f"/{path.stem if folder == 'commands' else first}"
        text = path.read_text(encoding="utf-8")
        for name in cat.shipped_names(cat.DATA_ROOT):
            # subagent_type: "NAME", the `NAME` agent, the **NAME** agent, spawn ONE NAME
            if re.search(rf'subagent_type: "{name}"|(?<![\w-]){name}[`*]* agents?\b|\bspawn [^.\n]*(?<![\w-]){name}\b', text):
                used.setdefault(name, set()).add(command)
    assert used == {name: set(re.findall(r"/[a-z-]+", users)) for name, users in cat.CORE_AGENTS.items()}
