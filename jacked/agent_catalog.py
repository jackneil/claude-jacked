"""Which shipped agents jacked installs (#405i).

Claude Code puts the description of each installed agent in every main-session
and subagent request, with no size cap. So jacked installs only the agents
that its own commands dispatch (CORE_AGENTS). Each other file in data/agents
is optional: the user turns it on with `jacked agents enable NAME` or in the
dashboard.

Two sets, and each consumer derives its set from here:

- SHIPPED (`shipped_files`): each file in data/agents. Uninstall, the list
  and the dashboard use it.
- WANTED (`wanted_files`): what the Claude, Codex and Antigravity installers
  write. An explicit decision wins, and CORE_AGENTS is the default.

The decisions live in ~/.claude/jacked-agents.json, in the shape of the skill
pack state (`jacked.packs`):
  {"version": 1, "agents": {<name>: {"state": "enabled"|"disabled", "at": iso}}}
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

from jacked import install_manifest as _mani
from jacked.atomic_io import atomic_write_text
from jacked.packs import _now_iso, jacked_home
from jacked.public_errors import PublicError, os_error_reason, public_message

logger = logging.getLogger(__name__)

# The agents that a shipped command or skill dispatches, each with the
# commands that use it.
CORE_AGENTS = {
    "double-check-reviewer": "/dcr and /dc",
    "pr-workflow-checker": "/pr and /jack-it-up",
}

DATA_ROOT = Path(__file__).parent / "data"
STATE_PATH_NAME = "jacked-agents.json"  # lives at home/.claude/jacked-agents.json
STATE_VERSION = 1
TURN_ON = "Turn one back on: jacked agents enable <name>"
# Serializes the read-modify-write of set_enabled in one process: the
# dashboard runs each toggle in a worker thread.
_STATE_LOCK = threading.Lock()


class AgentError(PublicError, OSError):
    """An OSError with a text for the user: the reason, with no last period.

    >>> str(AgentError("the disk is full")), isinstance(AgentError("x"), OSError)
    ('the disk is full', True)
    """


# --------------------------------------------------------------------------- #
# Decisions (home/.claude/jacked-agents.json)
# --------------------------------------------------------------------------- #

def _state_path(home: Path) -> Path:
    return Path(home) / ".claude" / STATE_PATH_NAME


def load_state_with_status(home: Path) -> tuple[dict, bool]:
    """``(decisions, damaged)``. A missing or damaged file gives no decision.

    `damaged` means that a file is there and its decisions cannot be read. The
    caller must then not remove an agent or write the file: the user can have
    turned that agent on. An agent with no entry has no decision, so the
    default applies. Unknown keys stay, so a file that a newer jacked wrote
    survives a load and save.

    >>> import tempfile
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     (Path(folder) / ".claude").mkdir()
    ...     load_state_with_status(folder)
    ...     for text in ("[damaged", "[]", '{"agents": 3}', '{"agents": {"x": "on"}, "later": 1}'):
    ...         size = _state_path(folder).write_text(text, encoding="utf-8")
    ...         load_state_with_status(folder)
    ({'agents': {}, 'version': 1}, False)
    ({'agents': {}, 'version': 1}, True)
    ({'agents': {}, 'version': 1}, True)
    ({'agents': {}, 'version': 1}, True)
    ({'agents': {}, 'later': 1, 'version': 1}, False)
    """
    path = _state_path(home)
    raw: object = None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except (ValueError, OSError) as e:
        logger.warning("Ignoring unreadable agents state %s: %s", path, e)
    state = {"agents": {}, **raw} if isinstance(raw, dict) else {"agents": None}
    entries = state["agents"]
    damaged = not isinstance(entries, dict)
    state["agents"] = {
        name: entry for name, entry in ({} if damaged else entries).items()
        if isinstance(entry, dict) and isinstance(entry.get("state"), str)
    }
    state.setdefault("version", STATE_VERSION)
    return state, damaged


def load_state(home: Path) -> dict:
    """The recorded decisions. A missing or damaged file gives none."""
    return load_state_with_status(home)[0]


def _load_undamaged(home: Path) -> dict:
    """The recorded decisions, or an AgentError when their file is damaged."""
    state, damaged = load_state_with_status(home)
    if damaged:
        raise AgentError(f"~/.claude/{STATE_PATH_NAME} is damaged. Fix or delete the file")
    return state


def keep_recorded_if_damaged(new: dict, recorded: dict, home: Path | None = None) -> None:
    """Carry each record that `new` lacks over from `recorded` when the
    decisions are damaged. `new` and `recorded` are the agents of the next and
    the last manifest of an installer, which prunes what `new` does not list.
    `home` is as in `wanted_files`.
    """
    if load_state_with_status(jacked_home() if home is None else home)[1]:
        for name, value in recorded.items():
            new.setdefault(name, value)


def save_state(home: Path, state: dict) -> None:
    """Write the decisions through the shared atomic writer."""
    atomic_write_text(_state_path(home), json.dumps(state, indent=2))


def set_enabled(home: Path, name: str, enabled: bool) -> None:
    """Record an explicit decision, so that later installs obey it.

    Both directions write an entry. A dropped entry would read as "no
    decision", and the next install would bring a disabled core agent back. A
    damaged file is never overwritten: that is an AgentError.
    """
    with _STATE_LOCK:
        state = _load_undamaged(home)
        state["agents"][name] = {"state": "enabled" if enabled else "disabled", "at": _now_iso()}
        save_state(home, state)


def wanted(name: str, state: dict) -> bool:
    """Whether the installers write the agent `name`: the explicit decision in
    `state` (from `load_state`) when there is one, else the default.

    >>> wanted("double-check-reviewer", {"agents": {}})
    True
    >>> wanted("readme-maintainer", {"agents": {}})
    False
    >>> wanted("readme-maintainer", {"agents": {"readme-maintainer": {"state": "enabled"}}})
    True
    >>> wanted("pr-workflow-checker", {"agents": {"pr-workflow-checker": {"state": "disabled"}}})
    False

    A state that this build does not know counts as no decision:

    >>> wanted("pr-workflow-checker", {"agents": {"pr-workflow-checker": {"state": "paused"}}})
    True
    """
    decision = state["agents"].get(name, {}).get("state")
    if decision in ("enabled", "disabled"):
        return decision == "enabled"
    return name in CORE_AGENTS


def core_warning(name: str, enabled: bool) -> str | None:
    """What stops working when the user turns a core agent off, else None.

    >>> core_warning("double-check-reviewer", False)
    '/dcr and /dc use this agent and will not find it. Turn it back on: jacked agents enable double-check-reviewer'
    >>> core_warning("double-check-reviewer", True) or core_warning("readme-maintainer", False)
    """
    if enabled or name not in CORE_AGENTS:
        return None
    return f"{CORE_AGENTS[name]} use this agent and will not find it. Turn it back on: jacked agents enable {name}"


# --------------------------------------------------------------------------- #
# The two sets
# --------------------------------------------------------------------------- #

def shipped_files(data_root: Path) -> list[Path]:
    """Each agent file of the package, sorted."""
    return sorted((Path(data_root) / "agents").glob("*.md"))


def shipped_names(data_root: Path) -> list[str]:
    """The name of each shipped agent, sorted."""
    return [src.stem for src in shipped_files(data_root)]


def wanted_files(data_root: Path, home: Path | None = None) -> list[Path]:
    """The shipped agent files that an installer writes, sorted.

    `home` is the parent of ~/.claude, where the decisions live. The default
    is jacked's home, for an installer that writes to a different tool's home.
    """
    state = load_state(jacked_home() if home is None else home)
    return [src for src in shipped_files(data_root) if wanted(src.stem, state)]


# --------------------------------------------------------------------------- #
# The Claude copies (home/.claude/agents)
# --------------------------------------------------------------------------- #

def _target(home: Path, src: Path) -> Path:
    return Path(home) / ".claude" / "agents" / src.name


def _is_package_file(target: Path, src: Path) -> bool:
    """True when `target` IS the packaged file, because ~/.claude/agents is a
    link into the package. A delete there would delete the source."""
    return target.parent.resolve() == src.parent.resolve()


def _is_ours(target: Path, src: Path, prior: dict | None) -> bool:
    """True when `target` is jacked's own unmodified copy.

    That is a link into the package (this one or a different checkout), or
    bytes that match the install manifest or the packaged file.
    """
    if target.is_symlink():
        link = target.resolve()
        if link == src.resolve() or link.parts[-4:] == ("jacked", "data", "agents", src.name):
            return True
    try:
        return _mani.is_jacked_flat(target, "agents", src.name, prior, src)
    except FileNotFoundError:  # a dead link to something that is not jacked's
        return False


def _sentence(names: list[str], before: str, after: str) -> str:
    noun = "agent" if len(names) == 1 else "agents"
    return f"{before.format(n=len(names), noun=noun)} ({', '.join(names)}). {after}"


@dataclass
class Retired:
    """What `retire_unwanted` did, as agent names."""

    removed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)    # not proven jacked's: the user's own now
    failed: list[str] = field(default_factory=list)  # locked: the next install tries again
    damaged: bool = False  # the decisions cannot be read, so nothing was removed

    def warnings(self) -> list[str]:
        """One sentence for each outcome that is not a plain removal."""
        lines = []
        if self.damaged:
            lines.append(f"~/.claude/{STATE_PATH_NAME} is damaged, so no agent was removed. "
                         "Fix or delete the file, then run jacked install.")
        if self.kept:
            lines.append(_sentence(
                self.kept, "Kept {n} optional {noun} that jacked cannot confirm as its own copy",
                "The copy in ~/.claude/agents is yours now, and jacked leaves it alone."))
        if self.failed:
            lines.append(_sentence(self.failed, "Could not remove {n} optional {noun}",
                                   "The next jacked install tries again."))
        return lines

    def record(self) -> dict:
        """The part of the last-install record for the agents. `notes` are the
        lines that the dashboard shows below the list of the changes.

        >>> Retired(removed=["a"], failed=["b"]).record()["notes"]
        ['Turn one back on: jacked agents enable <name>', 'Could not remove 1 optional agent (b). The next jacked install tries again.']
        """
        return {**asdict(self), "notes": ([TURN_ON] if self.removed else []) + self.warnings()}


def _recorded_agents(prior: dict | None) -> dict:
    """The agents of a manifest: the dict in it, or a new one when it has none."""
    artifacts = (prior or {}).get("artifacts")
    recorded = artifacts.get("agents") if isinstance(artifacts, dict) else None
    return recorded if isinstance(recorded, dict) else {}


def retire_unwanted(home: Path, data_root: Path, prior: dict | None, current: dict) -> Retired:
    """Remove jacked's unmodified copies of the agents that are not wanted.

    A modified copy stays in place and leaves the manifest: it is the user's
    agent from now on. `prior` is the manifest of the last install and
    `current` the source hashes that the next manifest records. Both are
    updated in place, so that the diff reports only what this call removed
    and the prune after it never moves a kept copy aside. When the decisions
    are damaged, each copy stays and keeps its record.
    """
    state, damaged = load_state_with_status(home)
    result = Retired(damaged=damaged)
    recorded = _recorded_agents(prior)
    for src in shipped_files(data_root):
        if wanted(src.stem, state):
            continue
        current.get("agents", {}).pop(src.name, None)
        if damaged:
            if src.name in recorded:
                current.setdefault("agents", {})[src.name] = recorded[src.name]
            continue
        target = _target(home, src)
        if not os.path.lexists(target) or _is_package_file(target, src):
            recorded.pop(src.name, None)
            continue
        try:
            ours = _is_ours(target, src, prior)
            if ours:
                target.unlink()
        except OSError as e:
            logger.warning("Could not remove %s: %s", target, e)
            if src.name in recorded:
                current.setdefault("agents", {})[src.name] = recorded[src.name]
            result.failed.append(src.stem)
            continue
        if ours:
            result.removed.append(src.stem)
        elif recorded.pop(src.name, None) is not None or prior is None:
            # Said once: later installs have a manifest that does not list it.
            result.kept.append(src.stem)
    return result


def report_retired(result: Retired, console) -> None:
    """Print one line for each outcome of `retire_unwanted` that occurred."""
    if result.removed:
        line = _sentence(result.removed, "Removed {n} optional {noun} that no jacked command uses", TURN_ON)
        console.print(f"[green][OK][/green] {line}", soft_wrap=True)
    for line in result.warnings():
        console.print(f"[yellow][!][/yellow] {line}", soft_wrap=True)


def switch(home: Path, data_root: Path, name: str, enabled: bool) -> Path | None:
    """Turn one shipped agent on or off: record the decision, then write or
    remove the Claude copy. The CLI and the dashboard share it.

    A copy that jacked does not own is never deleted or overwritten: it moves
    into ~/.claude/jacked-backups/agents/ first, and its new path is returned.
    Only then is the decision recorded, because an install overwrites the copy
    of an agent that is on. The decision comes before the change to jacked's
    own copy, so the next install finishes a switch that fails part-way.

    A failure is an OSError. After the move, it is an AgentError that names
    the new path of the user's copy.
    """
    from jacked.cli import _link_or_copy  # jacked.cli imports this module

    src = Path(data_root) / "agents" / f"{name}.md"
    target = _target(home, src)
    manifest_path = Path(home) / ".claude" / "jacked-manifest.json"
    prior = _mani.load(manifest_path)
    _load_undamaged(home)  # refuse before a file moves
    linked = _is_package_file(target, src)
    backup = None
    if not linked and os.path.lexists(target) and not _is_ours(target, src, prior):
        backup = _mani._move_aside_flat(target, "agents")
        logger.warning("preserved your own agent %s as %s", name, backup)
    try:
        set_enabled(home, name, enabled)
        if enabled and not linked:
            target.parent.mkdir(parents=True, exist_ok=True)
            _link_or_copy(src, target)
            _record_copy(manifest_path, prior, target)
        elif not linked:
            target.unlink(missing_ok=True)
    except OSError as e:
        if backup is None:
            raise
        raise AgentError(f"{failure_reason(e)}. Your own copy is now at {backup}") from e
    return backup


def failure_reason(exc: OSError) -> str:
    """The cause of a failed `switch`, for the CLI and the dashboard.

    >>> failure_reason(PermissionError(13, "Permission denied", "/home/u/x"))
    'Permission denied'
    >>> failure_reason(AgentError("the disk is full"))
    'the disk is full'
    """
    return public_message(exc, os_error_reason(exc))


def _record_copy(manifest_path: Path, manifest: dict | None, target: Path) -> None:
    """Record a copy that was written outside `jacked install`, so that a later
    install or uninstall can prove it is jacked's after the source changes. A
    missing or damaged manifest stays as it is, and the proof is then the
    comparison with the packaged file."""
    artifacts = manifest.get("artifacts") if isinstance(manifest, dict) else None
    if isinstance(artifacts, dict) and isinstance(artifacts.setdefault("agents", {}), dict):
        artifacts["agents"][target.name] = _mani._sha256_file(target)
        _mani._atomic_write_json(manifest_path, manifest)


def uninstall_agents(home: Path, data_root: Path, prior: dict | None) -> tuple[int, list[str]]:
    """Remove each agent that jacked installed, optional ones included, and
    the decisions. Returns the count of the removed agents and the file names
    of the modified ones, which move into ~/.claude/jacked-backups/agents/.

    An agent that is not wanted and not jacked's is the user's own: it stays.
    The shipped names leave `prior`, because the caller prunes the rest of it.
    """
    state = load_state(home)
    removed, preserved = 0, []
    for src in shipped_files(data_root):
        target = _target(home, src)
        if not os.path.lexists(target) or _is_package_file(target, src):
            continue
        try:
            if not wanted(src.stem, state) and not _is_ours(target, src, prior):
                continue
        except OSError as e:
            logger.warning("Could not read %s: %s", target, e)
            continue
        outcome = _mani.remove_or_preserve_flat(target, "agents", src.name, prior, src=src)
        if outcome == "removed":
            removed += 1
        elif outcome == "preserved":
            preserved.append(src.name)
    for src in shipped_files(data_root):
        _recorded_agents(prior).pop(src.name, None)
    _state_path(home).unlink(missing_ok=True)
    return removed, preserved


def rows(home: Path, data_root: Path) -> list[dict]:
    """One row for each shipped agent, for `jacked agents list` and the
    dashboard: core agents first. `on` is the decision, and `copy` is "jacked",
    "yours" (modified, or never jacked's) or ""."""
    state = load_state(home)
    prior = _mani.load(Path(home) / ".claude" / "jacked-manifest.json")
    out = []
    for src in shipped_files(data_root):
        target = _target(home, src)
        try:
            copy = "" if not os.path.lexists(target) else "jacked" if _is_ours(target, src, prior) else "yours"
        except OSError:
            copy = "yours"
        out.append({
            "name": src.stem,
            "core": src.stem in CORE_AGENTS,
            "on": wanted(src.stem, state),
            "copy": copy,
        })
    return sorted(out, key=lambda row: (not row["core"], row["name"]))
