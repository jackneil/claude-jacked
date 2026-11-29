"""The contract of the /test-diet skill: its frontmatter, its references, its commands and its ledger fields.

No test here pins a sentence of the skill. Each test reads the files of ``jacked/data/skills/test-diet`` and checks
them against the code that they name: the commands of ``jacked tests``, the field lists of the ledger module, and the
files of the skill folder. The Codex policy file, the Claude listing, the dashboard toggle and the install have their
own tests (``test_codex_implicit_invocation.py``, ``test_skill_listing.py``, ``test_dynamic_skills.py`` and
``test_codex_installer.py``).
"""

from __future__ import annotations

import re
import socket
from pathlib import Path

import yaml

from jacked.cli import main
from jacked.testdiet import ledger_model

SKILL = Path(__file__).resolve().parents[2] / "jacked" / "data" / "skills" / "test-diet"
REFERENCES = ("runners.md", "evidence.md", "slow-causes.md", "ledger.md", "lanes.md")
COMMAND_RE = re.compile(r"\bjacked tests ([a-z][a-z-]*)((?:[ \t]+[^\s`|]+)*)")
FENCE_RE = re.compile(r"```[^\n]*\n.*?```", re.S)
INLINE_RE = re.compile(r"`[^`\n]+`")


def _files() -> list[Path]:
    return [SKILL / "SKILL.md", *(SKILL / "references" / name for name in REFERENCES)]


def _frontmatter() -> dict:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\n"), "SKILL.md starts with its frontmatter"
    return yaml.safe_load(text.split("---\n", 2)[1])


def _code(text: str) -> list[str]:
    """The lines of each code block and each inline code span, with quoted text removed.

    The gate line prints a sentence that starts with "jacked tests". That sentence is in quotes, so it is not read as
    a command.
    """
    parts = [m.group(0) for m in FENCE_RE.finditer(text)]
    parts += [m.group(0) for m in INLINE_RE.finditer(FENCE_RE.sub("", text))]
    return [line for part in parts for line in part.splitlines()]


def _commands(text: str) -> list[str]:
    return [re.sub(r'"[^"]*"', '""', line) for line in _code(text)]


def test_frontmatter_has_the_name_and_blocks_model_invocation():
    front = _frontmatter()
    assert front["name"] == "test-diet"
    assert front["disable-model-invocation"] is True
    assert front["argument-hint"] == "[report | full | <path>]"
    assert "only the user" in front["description"].lower()


def test_the_skill_has_no_engine_marker():
    for path in _files():
        assert "<!-- ENGINE" not in path.read_text(encoding="utf-8"), path.name


def test_each_reference_that_the_skill_names_exists():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    named = set(re.findall(r"references/([a-z0-9-]+\.md)", text))
    assert named == set(REFERENCES)
    for name in named:
        assert (SKILL / "references" / name).is_file(), name
    assert sorted(path.name for path in (SKILL / "references").iterdir()) == sorted(REFERENCES)


def test_each_jacked_tests_command_in_the_skill_folder_exists_in_the_cli():
    group = main.commands["tests"]
    commands = {name: group.commands[name] for name in group.list_commands(None)}
    found = 0
    for path in _files():
        for line in _commands(path.read_text(encoding="utf-8")):
            for match in COMMAND_RE.finditer(line):
                found += 1
                sub, rest = match.group(1), match.group(2).split()
                assert sub in commands, f"{path.name}: jacked tests {sub}"
                command = commands[sub]
                if sub == "ledger" and rest:
                    assert rest[0] in command.commands, f"{path.name}: jacked tests ledger {rest[0]}"
                    command = command.commands[rest[0]]
                rest = rest[:rest.index("--")] if "--" in rest else rest
                options = {"--help"} | {opt for param in command.params for opt in param.opts if opt.startswith("--")}
                for token in rest:
                    option = token.strip("[]|.,;()").split("=", 1)[0]
                    if option.startswith("--"):
                        assert option in options, f"{path.name}: jacked tests {sub} {option}"
    assert found >= 10, "the skill names the commands of each step"


def test_each_ledger_field_in_ledger_md_is_a_field_of_the_ledger_module():
    # Ruling 16: the field lists are exported constants. ledger.md names each field in a code span.
    text = (SKILL / "references" / "ledger.md").read_text(encoding="utf-8")
    known = {*ledger_model.LEDGER_FIELDS, *ledger_model.ROW_FIELDS, *ledger_model.PROOF_FIELDS,
             *ledger_model.BATCH_FIELDS, *ledger_model.AREA_FIELDS, *ledger_model.FAILING_SET_FIELDS,
             *ledger_model.BLOB_FIELDS, *ledger_model.COMMITS_FIELDS, *ledger_model.COVERAGE_FIELDS,
             *ledger_model.COVERAGE_SIDE_FIELDS, *ledger_model.LOST_FIELDS, *ledger_model.NOT_COMPARED_FIELDS}
    named = set(re.findall(r'"([a-z_]+)":', "\n".join(_code(text))))
    assert named, "ledger.md holds an example ledger"
    assert named <= known, sorted(named - known)
    for fields in (ledger_model.LEDGER_FIELDS, ledger_model.ROW_FIELDS, ledger_model.PROOF_FIELDS):
        assert set(fields) <= named, sorted(set(fields) - named)


def test_the_skill_and_its_references_have_no_em_dash():
    for path in [*_files(), SKILL / "agents" / "openai.yaml"]:
        assert "—" not in path.read_text(encoding="utf-8"), path.name


def test_the_skill_text_names_no_host_and_no_address():
    """No address, no home folder and no name of the machine that runs the test.

    The names come from the machine at run time, so this file holds none.
    A home path names the login, so "/Users/" and "/home/" cover it.
    """
    address = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b[a-z0-9-]+\.(?:local|lan|internal|ts\.net)\b|@[a-z0-9-]+\.[a-z]")
    host = socket.gethostname().split(".")[0].lower()
    for path in _files():
        text = path.read_text(encoding="utf-8")
        assert not address.findall(text), (path.name, address.findall(text))
        for name in ("/Users/", "/home/", str(Path.home())):
            assert name not in text, (path.name, "a home folder")
        if len(host) > 3 and host != "localhost":
            assert host not in text.lower(), (path.name, "the host name of this machine")
