"""Read the runs of the history store one time, find a run by its ID, and keep the ID collections.

``jacked.testdiet.history`` writes and lists the runs. This module holds the
readers that the /test-diet commands add, so ``history.py`` does not grow.

An ID collection is the set of test IDs that the list command of a runner
gives on one clean tree (``jacked tests collect``). It uses the two-file
pattern of the runs, in ``<store>/collections/``: ``<id>.ids.json.gz`` (the
IDs) and then ``<id>.meta.json`` (the record). The meta file is written
last, so a collection with no meta file does not exist. A collection ID has
the form of a run ID. A collection holds test IDs, the tree, the folder, the
runner and the SHA-256 of the command, never the command text or the
listing text. ``history_prune.prune_collections`` deletes collections.
"""

from __future__ import annotations

import gzip
import json
import os
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from jacked.atomic_io import atomic_write_bytes
from jacked.regular_file import open_regular_fd
from jacked.testdiet import history, history_prune
from jacked.testdiet.ledger_model import HEX_RE, SHA256_RE
from jacked.testdiet.model import RUNNERS, SCHEMA, RunMeta, TreeId, clean_text

#: The folder of the collections in the store, and the suffixes of their two files.
COLLECTIONS = history.COLLECTIONS
IDS_SUFFIX = history.IDS_SUFFIX
META_SUFFIX = history.META_SUFFIX
_META_FIELDS = ("id", "created", "schema", "runner", "folder", "command_sha", "tree", "count")


def read_runs(store: Path) -> list[RunMeta]:
    """Return each run of ``store``, newest first: one read of the store.

    A damaged record is not in the list, and ``history.iter_runs`` prints
    one warning for it. A caller reads the store one time and passes the
    list on, so the warning prints one time.
    """
    return list(history.iter_runs(store))


def run_meta(runs: Sequence[RunMeta], run_id) -> RunMeta | None:
    """Return the run ``run_id`` of ``runs`` (a list of ``read_runs``), or None when it is not there.

    >>> run_meta([], "20261126T090000000000Z-0a0b0c0d") is None
    True
    """
    if not history.is_run_id(run_id):
        return None
    return next((meta for meta in runs if meta.id == run_id), None)


@dataclass(frozen=True)
class Collection:
    """The test IDs that one list command gave on one clean tree.

    ``folder`` is the folder that the command ran in, relative to the top of
    the work tree ("." at the top). ``command_sha`` is ``tree.command_sha``
    of the command and that folder. ``ids`` are sorted, in the form of
    ``listing.ids_from_listing``. An ID that the listing gives two times is in
    ``ids`` two times: it names two tests (ruling 38).
    """

    id: str
    created: str
    runner: str
    folder: str
    command_sha: str
    tree: TreeId
    ids: tuple[str, ...]


def write_collection(store: Path, collection: Collection) -> None:
    """Write ``collection`` into ``store``: the IDs file first, then the meta file. Each write is atomic."""
    collection_id = history.check_id(collection.id)
    folder = Path(store) / COLLECTIONS
    ids = sorted(collection.ids)
    # ASCII JSON: an ID that is not UTF-8 (a lone surrogate) is kept as an escape.
    raw = json.dumps({"runner": collection.runner, "ids": ids}, ensure_ascii=True,
                     separators=(",", ":")).encode("ascii")
    atomic_write_bytes(folder / f"{collection_id}{IDS_SUFFIX}", gzip.compress(raw, mtime=0), fsync=True)
    meta = {"id": collection_id, "created": collection.created, "schema": SCHEMA, "runner": collection.runner,
            "folder": collection.folder, "command_sha": collection.command_sha, "count": len(ids),
            "tree": {"commit": collection.tree.commit, "tree": collection.tree.tree,
                     "clean": collection.tree.clean}}
    text = json.dumps(meta, ensure_ascii=True, indent=1, sort_keys=True)
    # fsync: after a power loss, a meta file (the mark of a complete collection) is never empty.
    atomic_write_bytes(folder / f"{collection_id}{META_SUFFIX}", (text + "\n").encode("ascii"), fsync=True)


def read_collection(store: Path, collection_id: str) -> Collection | None:
    """Return the collection ``collection_id`` of ``store``, or None when it has no meta file.

    A meta file or an IDs file that is damaged, or that does not agree with
    the other, raises ``history.DamagedRecordError``. A file that is not a
    regular file raises ``NotRegularFileError``.
    """
    folder = Path(store) / COLLECTIONS
    name = history.check_id(collection_id)
    try:
        meta = json.loads(_read(folder / f"{name}{META_SUFFIX}"))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise history.DamagedRecordError("the meta file of the collection is not JSON") from exc
    if not _valid_meta(meta, name):
        raise history.DamagedRecordError("the meta file of the collection has a field of the wrong type")
    try:
        data = json.loads(gzip.decompress(_read(folder / f"{name}{IDS_SUFFIX}")))
    except FileNotFoundError as exc:
        raise history.DamagedRecordError("the collection has a meta file and no IDs file") from exc
    except (gzip.BadGzipFile, ValueError, EOFError, zlib.error) as exc:
        # BadGzipFile is an OSError: catch it here, so it does not go up as a read error (quality F6).
        raise history.DamagedRecordError("the IDs file of the collection cannot be read") from exc
    ids = data.get("ids") if isinstance(data, dict) else None
    if not (isinstance(ids, list) and all(isinstance(item, str) for item in ids)
            and data.get("runner") == meta["runner"] and len(ids) == meta["count"]):
        raise history.DamagedRecordError("the IDs file of the collection does not agree with its meta file")
    tree_value = meta["tree"]
    return Collection(id=name, created=meta["created"], runner=meta["runner"], folder=meta["folder"],
                      command_sha=meta["command_sha"], ids=tuple(ids),
                      tree=TreeId(commit=tree_value["commit"], tree=tree_value["tree"], clean=tree_value["clean"]))


def collection_ids(store: Path) -> set[str]:
    """Return the ID of each collection that has a meta file in ``store``."""
    return history.record_ids(Path(store) / COLLECTIONS)


def _read(path: Path) -> bytes:
    """Read a store file with no size limit, as ``history`` reads a run file. A link or a folder raises."""
    with os.fdopen(open_regular_fd(path), "rb") as handle:
        return handle.read()


def _valid_meta(meta, name: str) -> bool:
    """True when ``meta`` holds exactly the fields of a collection, each with the right type."""
    if not (isinstance(meta, dict) and set(meta) == set(_META_FIELDS)):
        return False
    tree_value = meta["tree"]
    tree_ok = (isinstance(tree_value, dict) and set(tree_value) == {"commit", "tree", "clean"}
               and all(isinstance(tree_value[k], str) and HEX_RE.fullmatch(tree_value[k])
                       for k in ("commit", "tree"))
               and isinstance(tree_value["clean"], bool))
    count = meta["count"]
    return (tree_ok and meta["id"] == name and meta["schema"] == SCHEMA and not isinstance(meta["schema"], bool)
            and meta["runner"] in RUNNERS
            and isinstance(meta["folder"], str) and isinstance(meta["created"], str)
            and isinstance(meta["command_sha"], str) and SHA256_RE.fullmatch(meta["command_sha"]) is not None
            and isinstance(count, int) and not isinstance(count, bool))


@dataclass(frozen=True)
class PruneOutput:
    """What ``jacked tests prune`` prints: the lines of standard output, the notices, and the exit code."""

    lines: tuple[str, ...]
    notices: tuple[str, ...]
    code: int


def prune_store(store: Path, before: date, *, dry_run: bool) -> PruneOutput:
    """Delete the runs and the collections of ``store`` before ``before``, and return what to print.

    A file that cannot be deleted gives one notice and exit 1, after both
    folders are pruned. The count of the collections that stay prints only
    when the store had a collection.
    """
    verb = "would delete" if dry_run else "deleted"
    had_collections = bool(collection_ids(store))
    notices: list[str] = []
    found: dict[str, list[str]] = {}
    for name, prune in (("runs", history_prune.prune), ("collections", history_prune.prune_collections)):
        try:
            found[name] = prune(store, before, dry_run=dry_run)
        except history_prune.PruneError as exc:
            found[name] = exc.deleted
            notices += [f"cannot delete {file_name} ({error})" for file_name, error in exc.failed]
    failed = bool(notices)
    lines = [clean_text(f"{verb} {run_id}") for run_id in found["runs"]]
    lines += [clean_text(f"{verb} the collection {collection_id}") for collection_id in found["collections"]]
    if not found["runs"] and not found["collections"] and not failed:
        notices.append(f"no run is before {before:%Y-%m-%d}. Nothing is deleted.")
    kept = len(history.run_ids(store) - set(found["runs"]))
    lines.append("1 run stays in the history." if kept == 1 else f"{kept} runs stay in the history.")
    if had_collections:
        kept = len(collection_ids(store) - set(found["collections"]))
        lines.append("1 collection stays in the history." if kept == 1 else f"{kept} collections stay in the history.")
    return PruneOutput(lines=tuple(lines), notices=tuple(notices), code=1 if failed else 0)
