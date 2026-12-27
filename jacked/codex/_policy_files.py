"""The files that an install adds to a skill folder, and the hash and copy that go with them.

The first is the Codex policy file of a skill that the Codex install makes from a command.

A command with ``disable-model-invocation: true`` is one that only the user
may start. Codex ignores that key and reads its own policy file,
``agents/openai.yaml``. So the skill that the install makes from such a
command gets that file. The hash and the write take the same extra files,
so the manifest of the next install matches the folder.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from ._beside import beside_templates
from ._fsutil import _copy_tree_with, _sha_dir, _sha_solo_skill
from ._generate import _split_command_frontmatter

# The Codex policy file of a skill that only the user may start. Codex
# documentation (read 2026-11-26): with false, "Codex won't implicitly invoke
# the skill based on user prompt; explicit $skill invocation still works".
CODEX_POLICY_PATH = "agents/openai.yaml"
CODEX_NO_IMPLICIT = "policy:\n  allow_implicit_invocation: false\n"


def _command_codex_policy(cmd: Path) -> Optional[str]:
    """The Codex policy file text for the skill made from command `cmd`.

    Returns `CODEX_NO_IMPLICIT` when the frontmatter of the command sets
    ``disable-model-invocation`` to a true value, else None. Claude Code does
    not start such a command by itself, and with this file Codex does not
    start the generated skill by itself. An invocation by name still works."""
    from jacked.skill_listing import truthy

    meta, _ = _split_command_frontmatter(cmd.read_text(encoding="utf-8"))
    if truthy(meta.get("disable-model-invocation")):
        return CODEX_NO_IMPLICIT
    return None


def command_skill_extras(cmd: Path) -> Optional[dict]:
    """Return the extra files of the skill made from ``cmd``, or None when it has none.

    They are the Codex policy file, and each template that the command says
    it reads beside itself (`beside_templates`). The data root is the parent
    of the ``commands`` folder that holds ``cmd``."""
    extras = beside_templates(cmd.read_text(encoding="utf-8"), cmd.parent.parent)
    policy = _command_codex_policy(cmd)
    if policy is not None:
        extras[CODEX_POLICY_PATH] = policy
    return extras or None


def command_skill_parts(cmd: Path, content: str, write: Callable) -> tuple[str, Callable]:
    """Return the expected hash and the copy function of the skill made from ``cmd``.

    ``write(dst, content, extras)`` writes the skill folder. The copy
    function calls it with the same extras that the hash has. ``write`` is a
    test seam: the installer passes a lambda that looks up
    ``installer._write_solo_skill`` at call time, so a test can patch it.
    """
    extras = command_skill_extras(cmd)
    return _sha_solo_skill(content, extras), lambda _src, dst: write(dst, content, extras)


def dir_skill_parts(src: Path, data_root: Path, copy: Callable) -> tuple[str, Callable]:
    """Return the expected hash and the copy function of the skill folder ``src``.

    ``copy(src, dst)`` is the plain tree copy. A skill that reads no template
    beside itself gets it back as it is, with the hash of ``src`` alone, so
    nothing changes for it. Any other skill gets a copy that adds the
    templates, and the hash of the folder with them in it. The Codex and the
    Antigravity install both call this, so the two manifests of the one
    shared folder record the same value.
    """
    extras = beside_templates((src / "SKILL.md").read_text(encoding="utf-8"), data_root)
    if not extras:
        return _sha_dir(src), copy
    return _sha_dir(src, extras), lambda s, d: _copy_tree_with(s, d, extras, copy)
