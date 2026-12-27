"""Template files that the Codex and Antigravity installs put beside a skill.

Claude Code reads its templates from ``~/.claude/jacked-templates``. That
folder is another CLI's home: Antigravity's shell is refused there. The one
folder that Codex and Antigravity can both always read is the skill's own,
under ``~/.agents/skills``. So a skill or command whose text says that it
reads a template "beside this file" gets that template beside it.

The text of the skill decides, never a list of names: a skill that starts or
stops reading a template changes what the install writes with no edit here.
"""

from __future__ import annotations

from pathlib import Path

from ._fsutil import _is_safe_name

#: What a skill writes after the template's name, in backticks, when it reads
#: the copy in its own folder first.
BESIDE = "beside this file"


def beside_templates(text: str, data_root: Path) -> dict:
    """Return each shipped template that `text` says it reads beside itself.

    The result maps the file name to its text. It is empty when `data_root`
    ships no templates or `text` names none of them that way.

    >>> import tempfile
    >>> root = Path(tempfile.mkdtemp())
    >>> _ = (root / "templates").mkdir()
    >>> _ = (root / "templates" / "goal-brief.md").write_text("brief", encoding="utf-8")
    >>> _ = (root / "templates" / "plan.html").write_text("plan", encoding="utf-8")
    >>> beside_templates("Read `goal-brief.md` beside this file or elsewhere.", root)
    {'goal-brief.md': 'brief'}
    >>> beside_templates("Copy ~/.claude/jacked-templates/plan.html and fill it.", root)
    {}
    >>> beside_templates("Read `goal-brief.md` beside this file.", root / "nothing")
    {}
    """
    templates = Path(data_root) / "templates"
    if not templates.is_dir():
        return {}
    return {
        tpl.name: tpl.read_text(encoding="utf-8")
        for tpl in sorted(templates.iterdir())
        if tpl.is_file() and _is_safe_name(tpl.name) and f"`{tpl.name}` {BESIDE}" in text
    }
