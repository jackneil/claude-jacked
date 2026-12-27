"""Manifest of jacked-installed artifacts, for change-summaries + safe pruning.

Records, per jacked version, the content hash of every artifact jacked ships
(skills/commands/agents/lenses/templates). Diffing the current source against
the prior manifest yields added/changed/removed/unchanged — correct in both
copy and editable/symlink installs (it compares source-now vs source-at-last-install).
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from jacked.atomic_io import atomic_write_text

logger = logging.getLogger(__name__)

DEFAULT_MANIFEST_PATH = Path.home() / ".claude" / "jacked-manifest.json"


@dataclass(frozen=True)
class Category:
    key: str
    src_glob: str          # relative to data_root
    dest_subpath: str      # under ~/.claude
    is_skill_dir: bool = False

    def name_of(self, src_file: Path) -> str:
        return src_file.parent.name if self.is_skill_dir else src_file.name

    def prune_target(self, name: str, home: Path) -> Path:
        base = home / ".claude" / self.dest_subpath
        return base / name  # skill dir or file; both live directly under base


CATEGORIES = [
    Category("skills", "skills/*/SKILL.md", "skills", is_skill_dir=True),
    Category("commands", "commands/*.md", "commands"),
    Category("agents", "agents/*.md", "agents"),
    Category("lenses", "lenses/*.md", "lenses"),
    Category("templates", "templates/*.[hm]*", "jacked-templates"),
]


@dataclass
class CategoryDiff:
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)


@dataclass
class ManifestDiff:
    by_category: dict  # key -> CategoryDiff

    def unchanged_count(self) -> int:
        return sum(len(c.unchanged) for c in self.by_category.values())

    def has_changes(self) -> bool:
        return any(c.added or c.changed or c.removed for c in self.by_category.values())

    def to_changes_dict(self) -> dict:
        return {
            k: {"added": c.added, "changed": c.changed, "removed": c.removed}
            for k, c in self.by_category.items()
        }


def _sha256_file(p: Path) -> str:
    return "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()


# Sidecar-aware protection. `artifacts.skills` keeps its original meaning (the
# SKILL.md hash) for backward compatibility; `artifacts.skills_dirs` is a
# parallel map of FULL-DIR hashes, recorded from the dirs jacked actually wrote.
# A manifest without skills_dirs predates the feature: the guards then fall back
# to the SKILL.md check alone, so old installs upgrade without spurious backups.
SKILLS_DIRS_KEY = "skills_dirs"
MANIFEST_FORMAT = 2

# Editor/OS droppings and byte-code caches are never jacked's content, and a
# .DS_Store appearing after install must not make a dir look user-modified.
_HASH_IGNORE_NAMES = frozenset({".DS_Store", "Thumbs.db"})


def _hashable_files(d: Path) -> list:
    return sorted(
        p for p in d.rglob("*")
        if p.is_file()
        and p.name not in _HASH_IGNORE_NAMES
        and p.suffix != ".pyc"
        and "__pycache__" not in p.parts
    )


def skill_content_hash(skill_dir) -> Optional[str]:
    """Full-dir hash of a skill (relative paths + file bytes, stable order).

    Mirrors the Codex installer's `_sha_dir`, so a modified SIDECAR changes the
    hash even when SKILL.md is untouched. None if the dir is missing/unreadable."""
    skill_dir = Path(skill_dir)
    if not skill_dir.is_dir():
        return None
    h = hashlib.sha256()
    try:
        for f in _hashable_files(skill_dir):
            h.update(f.relative_to(skill_dir).as_posix().encode())
            h.update(f.read_bytes())
    except OSError as e:
        logger.warning("Could not hash %s: %s", skill_dir, e)
        return None
    return "sha256:" + h.hexdigest()


def hash_installed_skill_dirs(home, names) -> dict:
    """Full-dir hashes of the INSTALLED ~/.claude/skills/<name> dirs.

    Hashing what was written, not the source, keeps the value exact: the
    record must match the dir that a later run compares, whatever the copy
    step put there (links in editable mode, copies otherwise)."""
    base = Path(home) / ".claude" / "skills"
    out: dict = {}
    for name in names:
        if not _is_safe_name(name):
            continue
        digest = skill_content_hash(base / name)
        if digest:
            out[name] = digest
    return out


def keep_prior_skill_records(current: dict, prior: Optional[dict], names) -> None:
    """Give each skill in `names` the record that `prior` holds for it.

    `names` are the skills that an install skipped. The install did not write
    them, so the source hashes in `current` describe nothing on disk. The
    SKILL.md hash and the dir hash of the prior manifest stay instead. Then
    the diff reports no change for the skill, the prune never takes it for a
    removed skill, and a later run still knows a copy that jacked owns. A
    skill with no prior record gets no record. Updates `current` in place.

    >>> cur = {"skills": {"a": "new", "b": "new"}, "skills_dirs": {"c": "x"}}
    >>> keep_prior_skill_records(cur, {"artifacts": {"skills": {"a": "old"}}}, {"a", "b"})
    >>> cur
    {'skills': {'a': 'old'}, 'skills_dirs': {'c': 'x'}}
    """
    for name in names:
        for key in ("skills", SKILLS_DIRS_KEY):
            bucket = current.setdefault(key, {})
            recorded = _recorded(prior, key, name)
            if recorded is None:
                bucket.pop(name, None)
            else:
                bucket[name] = recorded


def hash_source(data_root) -> dict:
    data_root = Path(data_root)
    out: dict = {}
    for cat in CATEGORIES:
        names: dict = {}
        for src in sorted(data_root.glob(cat.src_glob)):
            try:
                names[cat.name_of(src)] = _sha256_file(src)
            except OSError as e:
                logger.warning("Could not hash %s: %s", src, e)
        out[cat.key] = names
    return out


def _is_safe_name(name) -> bool:
    """True iff `name` is a single, safe path component (no separators, no
    traversal). Manifest-supplied names are joined onto real dirs during
    prune/uninstall; ``../foo`` or ``a/b`` must never drive a delete."""
    if not isinstance(name, str) or name in ("", ".", ".."):
        return False
    if "/" in name or "\\" in name:
        return False
    return Path(name).name == name


def skill_dir_hash(skill_dir) -> Optional[str]:
    """Hash of an INSTALLED skill dir's ``SKILL.md``, comparable to a manifest
    entry (manifest skill hashes are the source ``SKILL.md`` hash, and install
    copies/symlinks that file verbatim). None if it is missing/unreadable.

    Sidecar files are deliberately out of scope: the manifest records one hash
    per skill (its SKILL.md), so that is the granularity the guards can check."""
    p = Path(skill_dir) / "SKILL.md"
    try:
        return _sha256_file(p)
    except OSError:
        return None


def _recorded(manifest: Optional[dict], key: str, name: str) -> Optional[str]:
    value = ((manifest or {}).get("artifacts", {}).get(key) or {}).get(name)
    return value if isinstance(value, str) else None


def is_jacked_skill_dir(skill_dir, name: str, manifest: Optional[dict], src_dir=None) -> bool:
    """True iff `skill_dir` is still jacked's own copy of skill `name`.

    Requires the ``SKILL.md`` hash to match what `manifest` recorded AND, when a
    full-dir hash was recorded for it, the whole dir to match too — so an edited
    SIDECAR also marks the dir as the user's. A format-1 manifest (which never
    recorded dir hashes) owns the dir on the SKILL.md match only when every file
    path in it is also in ``src_dir``: the install replaces the whole dir, so a
    file the user added must make it the user's (it is backed up, not deleted).

    False with no ``skills`` entry (pre-manifest installs may be the user's).
    Callers also accept a dir consistent with the source (`is_source_subset`)."""
    recorded_md = _recorded(manifest, "skills", name)
    if recorded_md is None or skill_dir_hash(skill_dir) != recorded_md:
        return False
    recorded_dir = _recorded(manifest, SKILLS_DIRS_KEY, name)
    if recorded_dir is not None:
        return skill_content_hash(skill_dir) == recorded_dir
    # No dir hash: format >= 2 records them, so a missing entry is unknown
    # provenance. Format 1 predates them: accept the SKILL.md match (no spurious
    # backups on upgrade) only for a dir with no path the source lacks.
    return _manifest_format(manifest) < 2 and src_dir is not None and all(
        (Path(src_dir) / f.relative_to(skill_dir)).is_file() for f in _hashable_files(Path(skill_dir)))


def _manifest_format(manifest: Optional[dict]) -> int:
    try:
        return int((manifest or {}).get("format", 1) or 1)
    except (TypeError, ValueError):
        return 1


def is_source_subset(skill_dir, src_dir) -> bool:
    """True iff EVERY file in `skill_dir` byte-matches the same relative path in
    `src_dir` (extra files in the source are fine, extra files here are not).

    Install replaces the dir as a whole: it copies the source tree into a new
    staging dir and renames that dir into place. So a dir jacked owns holds
    exactly the files of one state of the source. Comparing
    against the CURRENT source is the practical test, and it is what stops an
    editable/dev install from backing up jacked's OWN dir after the source moved
    (a `git pull` changes SKILL.md and the file set, so the recorded hashes both
    miss). Any user file, or any user edit, breaks the subset and returns False."""
    skill_dir, src_dir = Path(skill_dir), Path(src_dir)
    if not (skill_dir.is_dir() and src_dir.is_dir()):
        return False
    try:
        for f in _hashable_files(skill_dir):
            peer = src_dir / f.relative_to(skill_dir)
            if not peer.is_file() or peer.read_bytes() != f.read_bytes():
                return False
    except OSError as e:
        logger.warning("Could not compare %s with %s: %s", skill_dir, src_dir, e)
        return False
    return True


def backups_root(skill_dir: Path) -> Path:
    """Where preserved dirs go: ``<skills-parent>/jacked-backups/skills``.

    Out of the live skills tree on purpose. A backup left INSIDE ~/.claude/skills
    (or ~/.agents/skills) is a discoverable duplicate skill the agent can load,
    and those copies accumulate forever."""
    return skill_dir.parents[1] / "jacked-backups" / "skills"


def backup_dir_for(skill_dir: Path, name: str, now=None) -> Path:
    """First unused ``<backups_root>/<name>-<UTC timestamp>`` path, so an earlier
    preserved copy is never clobbered."""
    from datetime import datetime, timezone

    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    base = backups_root(skill_dir) / f"{name}-{stamp}"
    backup, n = base, 2
    while backup.exists() or backup.is_symlink():
        backup = base.with_name(f"{base.name}-{n}")
        n += 1
    return backup


def preserve_user_skill_dir(
    skill_dir, name: str, src_dir, manifest: Optional[dict]
) -> Optional[Path]:
    """Never destroy a user's OWN ~/.claude/skills/<name> on a name collision.

    Before install overwrites `skill_dir`, move it aside to
    ``~/.claude/jacked-backups/skills/<name>-<timestamp>`` unless it is jacked's
    own copy (per `manifest`) or consistent with `src_dir`, the source about to
    be installed. Returns the backup path when it moved one, else None."""
    skill_dir = Path(skill_dir)
    if not (skill_dir.exists() or skill_dir.is_symlink()):
        return None
    if is_jacked_skill_dir(skill_dir, name, manifest, src_dir):
        return None
    if src_dir is not None and is_source_subset(skill_dir, src_dir):
        return None  # nothing here that the source doesn't already carry
    backup = backup_dir_for(skill_dir, name)
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(skill_dir), str(backup))
    logger.warning("preserved your existing skill %s as %s", name, backup)
    return backup


def skill_removal_decision(
    skill_dir, name: str, manifest: Optional[dict], src_dir
) -> tuple:
    """Uninstall gate: ``(remove?, reason_to_keep)`` for one skill dir.

    Removes a dir jacked owns per the manifest, or (when the manifest is absent,
    corrupt, or silent about it) one whose every file still matches the packaged
    source. Anything else is kept, with a reason the caller can print."""
    if is_jacked_skill_dir(skill_dir, name, manifest, src_dir):
        return True, ""
    if src_dir is not None and is_source_subset(skill_dir, src_dir):
        return True, ""
    if manifest is None:
        return False, (
            f"no install manifest found for {name}; kept. "
            "Remove it manually if it is not yours."
        )
    return False, "it no longer matches what jacked installed"


def load_with_status(path=DEFAULT_MANIFEST_PATH) -> tuple:
    """``(manifest, status)`` where status is ``ok``, ``missing`` or ``corrupt``.

    Uninstall needs the distinction: "never installed here" and "the manifest is
    damaged" both yield no manifest, but only the second deserves a warning."""
    path = Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8")), "ok"
    except FileNotFoundError:
        return None, "missing"
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        logger.warning("Ignoring unreadable manifest %s: %s", path, e)
        return None, "corrupt"


def load(path=DEFAULT_MANIFEST_PATH) -> Optional[dict]:
    return load_with_status(path)[0]


def diff(prior: Optional[dict], current: dict) -> ManifestDiff:
    prior_arts = (prior or {}).get("artifacts", {})
    by_cat: dict = {}
    for cat in CATEGORIES:
        cur = current.get(cat.key, {})
        old = prior_arts.get(cat.key, {})
        cd = CategoryDiff()
        for name in sorted(cur):
            if name not in old:
                cd.added.append(name)
            elif old[name] != cur[name]:
                cd.changed.append(name)
            else:
                cd.unchanged.append(name)
        for name in sorted(old):
            if name not in cur:
                cd.removed.append(name)
        by_cat[cat.key] = cd
    return ManifestDiff(by_cat)


def write(path, version: str, current_hashes: dict, now_iso: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": version,
        "format": MANIFEST_FORMAT,
        "written_at": now_iso,
        "artifacts": current_hashes,
    }
    _atomic_write_json(path, data)


def _atomic_write_json(path: Path, data) -> None:
    """Write JSON to `path` through the shared atomic writer. Each write gets
    its own temp file, so `jacked install` and a dashboard toggle in another
    process never overwrite each other's half-written file. The temp file is
    removed when anything fails."""
    atomic_write_text(path, json.dumps(data, indent=2))


def record_installed_skill(path, name: str, skill_dir) -> bool:
    """Record ONE skill dir that jacked just wrote outside `jacked install`.

    The dashboard toggle installs a single skill. Without this record, a later
    upgrade or uninstall cannot prove the dir is jacked's once the packaged
    source moves on, and would back it up or keep it as the user's. Sets the
    same two entries `install` writes: ``skills[name]`` (the SKILL.md hash)
    and ``skills_dirs[name]`` (the full-dir hash). Both are hashed from the dir
    as written, like `hash_installed_skill_dirs`, so a source that moves during
    the copy cannot make the record disagree with the disk.

    Updates an existing, readable manifest only. A missing manifest means
    `jacked install` never ran here, and a corrupt one must not be clobbered;
    both return False and the uninstall gate falls back to its source
    comparison. Other keys (version, format, other artifacts) are kept as-is.
    """
    path = Path(path)
    if not _is_safe_name(name):
        return False
    manifest, status = load_with_status(path)
    if status != "ok" or not isinstance(manifest, dict):
        return False
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict):
        return False
    md_hash = skill_dir_hash(skill_dir)
    dir_hash = skill_content_hash(skill_dir)
    if md_hash is None or dir_hash is None:
        return False
    for key, value in (("skills", md_hash), (SKILLS_DIRS_KEY, dir_hash)):
        section = artifacts.get(key)
        if not isinstance(section, dict):
            section = artifacts[key] = {}
        section[name] = value
    _atomic_write_json(path, manifest)
    return True


def _move_aside_flat(target: Path, key: str, now=None) -> Path:
    """Move a flat artifact to ``~/.claude/jacked-backups/<key>/<stem>-<ts><ext>``.

    Same contract as `backup_dir_for`: outside the live tree, never clobbers an
    earlier backup."""
    from datetime import datetime, timezone

    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    root = target.parents[1] / "jacked-backups" / key
    base = root / f"{target.stem}-{stamp}{target.suffix}"
    backup, n = base, 2
    while backup.exists() or backup.is_symlink():
        backup = base.with_name(f"{target.stem}-{stamp}-{n}{target.suffix}")
        n += 1
    root.mkdir(parents=True, exist_ok=True)
    shutil.move(str(target), str(backup))
    return backup


def prune_removed(
    d: ManifestDiff, home, prior: Optional[dict] = None
) -> tuple[list[str], list[str]]:
    """Delete artifacts jacked shipped before but no longer ships.

    Returns ``(pruned, preserved)``. When `prior` (the manifest that recorded
    them) is supplied, a skill DIR is deleted only if its content still matches
    what jacked installed; a dir the user modified or recreated is left in place
    and logged. A format-1 skill dir whose SKILL.md still matches, and a FLAT
    artifact whose bytes no longer match, move into ``~/.claude/jacked-backups/``
    instead, and are reported in `preserved`."""
    home = Path(home)
    pruned: list[str] = []
    preserved: list[str] = []
    cat_by_key = {c.key: c for c in CATEGORIES}
    for key, cd in d.by_category.items():
        cat = cat_by_key.get(key)
        if not cat:
            continue
        for name in cd.removed:
            if not _is_safe_name(name):
                continue
            target = cat.prune_target(name, home)
            if (cat.is_skill_dir and prior is not None and target.is_dir()
                    and not target.is_symlink()
                    and not is_jacked_skill_dir(target, name, prior)):
                if _manifest_format(prior) < 2 and skill_dir_hash(target) == _recorded(prior, "skills", name):
                    preserve_user_skill_dir(target, name, None, prior)  # files unproven: move aside
                    preserved.append(f"{key}/{name}")
                    continue
                logger.warning(
                    "leaving skill dir %s in place: it no longer matches what "
                    "jacked installed (you likely modified or recreated it)", target,
                )
                continue
            try:
                if target.is_symlink():
                    target.unlink()
                    pruned.append(f"{key}/{name}")
                elif cat.is_skill_dir and target.is_dir():
                    shutil.rmtree(target)
                    pruned.append(f"{key}/{name}")
                elif target.exists():
                    # Positive proof only: delete when the bytes still match the
                    # recorded hash; anything else (edited file, unreadable file,
                    # malformed manifest value) is moved aside, never unlinked.
                    recorded = _recorded(prior, key, name)
                    try:
                        current = _sha256_file(target)
                    except OSError:
                        current = None
                    if recorded is not None and current == recorded:
                        target.unlink()
                        pruned.append(f"{key}/{name}")
                    else:
                        backup = _move_aside_flat(target, key)
                        logger.warning(
                            "preserved your modified %s as %s (jacked no longer "
                            "ships it)", target, backup,
                        )
                        preserved.append(f"{key}/{name}")
            except OSError as e:
                logger.warning("Could not prune %s: %s", target, e)
    return pruned, preserved


def is_jacked_flat(target, key, name, prior: Optional[dict], src=None) -> bool:
    """True iff the bytes at `target` match the recorded manifest hash, or the
    packaged source `src` (for an install that left no record). Reads through a
    link, and raises OSError when `target` cannot be read."""
    current = _sha256_file(Path(target))
    if _recorded(prior, key, name) == current:
        return True
    try:
        return src is not None and current == _sha256_file(Path(src))
    except OSError:
        return False


def remove_or_preserve_flat(target, key, name, prior: Optional[dict], src=None) -> Optional[str]:
    """Uninstall's gate for one flat artifact: ``"removed"``, ``"preserved"``,
    or None when nothing exists at the path (or it could not be removed).

    A symlink (jacked's own editable-install mechanism) is unlinked, and so is
    a file that `is_jacked_flat` proves. Anything else was edited by the user
    and is moved into ``~/.claude/jacked-backups/<category>/`` instead."""
    target = Path(target)
    if not (target.exists() or target.is_symlink()):
        return None
    try:
        if target.is_symlink() or is_jacked_flat(target, key, name, prior, src):
            target.unlink()
            return "removed"
        backup = _move_aside_flat(target, key)
        logger.warning("preserved your modified %s as %s", target, backup)
        return "preserved"
    except OSError as e:
        logger.warning("Could not remove %s: %s", target, e)
        return None


def migrated_skill_names(data_root) -> set[str]:
    """Names of shipped skills that absorbed a former command body.

    The ``<!-- ENGINE -->`` marker line IS the producer's record of the
    migration, so the set is derived from the data tree rather than restated as
    a list that could drift."""
    out: set[str] = set()
    for skill_md in Path(data_root).glob("skills/*/SKILL.md"):
        try:
            text = skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if any(line.strip() == "<!-- ENGINE -->" for line in text.splitlines()):
            out.add(skill_md.parent.name)
    return out


def sweep_migrated_commands(home, skill_names, prior: Optional[dict]) -> tuple[list[str], list[str]]:
    """Belt-and-braces cleanup for commands that became skills.

    A ``~/.claude/commands/<name>.md`` whose name is one of the MIGRATED skills
    (`migrated_skill_names`) is usually a leftover from an older dual-shipped
    install. With a usable prior manifest the diff-driven prune already handled
    it; without one (missing or corrupt manifest) `diff` reports nothing
    removed, the file survives forever, and the freshly written manifest —
    which no longer lists it — makes it unreachable by every later prune AND by
    uninstall. This sweep closes that hole with positive proof only: the file
    (or symlink target) is deleted when its bytes still match the recorded
    manifest hash. Anything unproven — no manifest, edited bytes, a user's own
    file or dotfile symlink that merely shares the name — is LEFT IN PLACE and
    reported in `stale` so the caller can tell the user about it (the shipped
    skill shadows it in Claude Code, so it is inert; touching it without proof
    would be worse than the clutter). Returns ``(removed, stale)``."""
    home = Path(home)
    removed: list[str] = []
    stale: list[str] = []
    for name in sorted(skill_names):
        if not _is_safe_name(name):
            continue
        target = home / ".claude" / "commands" / f"{name}.md"
        if not (target.exists() or target.is_symlink()):
            continue
        try:
            recorded = _recorded(prior, "commands", f"{name}.md")
            # _sha256_file reads THROUGH a symlink, so jacked's own
            # editable-install links match their recorded source hash too.
            if recorded is not None and _sha256_file(target) == recorded:
                target.unlink()
                removed.append(f"commands/{name}.md")
            else:
                stale.append(f"commands/{name}.md")
        except OSError as e:
            logger.warning("Could not sweep %s: %s", target, e)
            stale.append(f"commands/{name}.md")
    return removed, stale
