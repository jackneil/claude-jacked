"""The local store of test runs.

Each run is two files in ``<store>/runs/``: ``<id>.tests.json.gz`` (the
tests) and then ``<id>.meta.json`` (the record). The meta file is the commit
marker: a run with no meta file does not exist. No file is shared between
runs, so two sessions that write at the same time cannot damage a record.
Each file is written atomically.

The store holds IDs, numbers, states and the class name of a failure. It
holds no failure message, no test output and no command text. Nothing is
deleted automatically: ``history_prune.prune`` deletes on request.

The ID collections of /test-diet (``jacked.testdiet.store``) use the same
two-file pattern in ``<store>/collections/``: ``<id>.ids.json.gz``, then
``<id>.meta.json``. ``history_prune.prune_collections`` deletes them as
``history_prune.prune`` deletes the runs.
"""

from __future__ import annotations

import dataclasses
import gzip
import json
import os
import re
import secrets
import zlib
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from jacked.atomic_io import atomic_write_bytes
from jacked.regular_file import open_regular_fd
from jacked.testdiet.model import (
    LABEL_RE,
    MACHINE_ID_RE,
    STATES,
    CaseResult,
    RunData,
    RunMeta,
    TreeId,
    emit,
    error_text,
)
from jacked.testdiet.summary import (  # noqa: F401 -- the summary of a run, read from history too
    counts_of,
    failing_of,
    failing_set_summary,
    failing_signature,
    flaky_of,
    sum_test_seconds,
    verdict_of,
)

RUNS = "runs"
META_SUFFIX = ".meta.json"
TESTS_SUFFIX = ".tests.json.gz"
#: The folder of the ID collections of /test-diet, and the suffix of the IDs file of a collection.
COLLECTIONS = "collections"
IDS_SUFFIX = ".ids.json.gz"
#: A run ID: the UTC time to the microsecond, then 8 random hex characters.
# Explicit ASCII classes, not \d: \d also matches digits such as U+0660, and a
# pattern that embeds this one (``_TEMP_RE``) does not get the flag of this one.
RUN_ID_RE = re.compile(r"([0-9]{8})T[0-9]{12}Z-[0-9a-f]{8}", re.ASCII)

_HEX_ID_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_HASH_FIELDS = ("command_sha", "inputs_sha", "failing_sig")
#: The ``inputs_sha`` of a run whose ``--input`` files could not be hashed.
#: ``seen`` never matches it. It is not None, because None means "no --input".
INPUTS_UNAVAILABLE = "unavailable"
#: The ``inputs_sha`` of a stored record whose value is not valid (damaged, or forged).
#: It never equals a request value and never proves a tree. None stays reserved
#: for a record of a run with no ``--input``.
INPUTS_INVALID = "invalid"
_META_FIELDS = tuple(f.name for f in dataclasses.fields(RunMeta))
_CASE_FIELDS = tuple(f.name for f in dataclasses.fields(CaseResult))
_TUPLE_FIELDS = ("failing", "flaky")
_INT_FIELDS = ("exit_code",)
_NUMBER_FIELDS = ("wall_seconds", "seconds_reported", "load_start", "load_end", "child_cpu_seconds",
                  "test_seconds")
_BOOL_FIELDS = ("tree_changed", "on_default_branch", "interrupted", "inputs_changed")


class DamagedRecordError(ValueError):
    """A file of the store cannot be read as a record."""


def _read(path: Path) -> bytes:
    """Read a store file. A path that is not a regular file raises ``NotRegularFileError``."""
    with os.fdopen(open_regular_fd(path), "rb") as handle:
        return handle.read()


def id_time(run_id: str) -> datetime:
    """Return the UTC time of a run ID: the clock of the machine that wrote the run.

    >>> id_time("20261126T090501000007Z-0a1b2c3d").isoformat()
    '2026-11-26T09:05:01.000007+00:00'
    """
    return datetime.strptime(run_id[:21], "%Y%m%dT%H%M%S%f").replace(tzinfo=timezone.utc)


def new_run_id(now: datetime | None = None) -> str:
    """Return a new run ID. IDs sort in the order of their UTC time.

    >>> new_run_id(datetime(2026, 11, 26, 9, 5, 1, 7, tzinfo=timezone.utc))[:23]
    '20261126T090501000007Z-'
    """
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return f"{moment:%Y%m%dT%H%M%S%f}Z-{secrets.token_hex(4)}"


def is_run_id(name) -> bool:
    """True when ``name`` matches ``RUN_ID_RE`` and its time is real. A month 13 is not a run file, so it stays."""
    if not isinstance(name, str) or not RUN_ID_RE.fullmatch(name):
        return False
    try:
        id_time(name)
    except ValueError:
        return False
    return True


def check_id(run_id: str) -> str:
    """Return ``run_id`` when it is a valid run ID. Else raise ``ValueError``."""
    if not is_run_id(run_id):
        raise ValueError("a run ID must be <UTC time>Z-<8 hex characters>")
    return run_id


def write_run(store: Path, meta: RunMeta, data: RunData | None) -> None:
    """Write one run into ``store``: the tests file first, then the meta file.

    With no ``data``, only the meta file is written.
    """
    run_id = check_id(meta.id)
    runs = Path(store) / RUNS
    if data is not None:
        payload = {"runner": data.runner, "seconds_reported": data.seconds_reported,
                   "tests": [_case_dict(case) for case in data.tests]}
        # ASCII JSON: a file name that is not UTF-8 (a lone surrogate) is kept as an escape.
        raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        atomic_write_bytes(runs / f"{run_id}{TESTS_SUFFIX}", gzip.compress(raw, mtime=0), fsync=True)
    text = json.dumps(dataclasses.asdict(meta), ensure_ascii=True, indent=1, sort_keys=True)
    # fsync: after a power loss, a meta file (the mark of a complete run) is never empty.
    atomic_write_bytes(runs / f"{run_id}{META_SUFFIX}", (text + "\n").encode("ascii"), fsync=True)


def _is(value, kinds) -> bool:
    # bool is an int in Python; a number field never takes a bool.
    return isinstance(value, kinds) and not isinstance(value, bool)


def _meta_from(run_id: str, raw) -> RunMeta:
    """Build a RunMeta from the JSON of a meta file.

    A field that this version does not know is ignored. A field that the
    file does not hold is None (an empty tuple for ``failing`` and
    ``flaky``). A machine label that does not match ``LABEL_RE``, a
    machine identity that does not match ``MACHINE_ID_RE`` and a schema
    that is not an integer read as None, and the record is still read.
    Another field of the wrong type makes the file damaged.
    """
    if not isinstance(raw, dict):
        raise DamagedRecordError("the meta file is not an object")
    values: dict = {}
    for name in _META_FIELDS:
        value = raw.get(name)
        if name == "id":
            value = run_id
        elif name in _TUPLE_FIELDS:
            value = () if value is None else value
            if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
                raise DamagedRecordError(f"{name} is not a list of IDs")
            value = tuple(value)
        elif name == "machine":
            # A label that is not valid reads as empty. The record is not damaged.
            value = value if isinstance(value, str) and LABEL_RE.fullmatch(value) else None
        elif name == "machine_id":
            value = value if isinstance(value, str) and MACHINE_ID_RE.fullmatch(value) else None
        elif name in _HASH_FIELDS:
            value = _hash_value(name, value)
        elif name == "schema":
            # A version that is not an integer reads as no version: seen never uses the record.
            value = value if _is(value, int) else None
        elif value is None:
            pass
        elif name == "tree":
            value = _tree_from(value)
        elif name == "counts":
            if not isinstance(value, dict) or not all(_is(v, int) for v in value.values()):
                raise DamagedRecordError("counts is not a map of numbers")
        elif name in _INT_FIELDS:
            if not _is(value, int):
                raise DamagedRecordError(f"{name} is not an integer")
        elif name in _NUMBER_FIELDS:
            if not _is(value, (int, float)):
                raise DamagedRecordError(f"{name} is not a number")
        elif name in _BOOL_FIELDS:
            if not isinstance(value, bool):
                raise DamagedRecordError(f"{name} is not true or false")
        elif not isinstance(value, str):
            raise DamagedRecordError(f"{name} is not text")
        values[name] = value
    return RunMeta(**values)


def _tree_from(value) -> TreeId | None:
    """A tree identity, or None when a sub-field is missing or has the wrong type."""
    if not isinstance(value, dict):
        return None
    commit, tree_hash, clean = value.get("commit"), value.get("tree"), value.get("clean")
    if not (isinstance(commit, str) and _HEX_ID_RE.fullmatch(commit)
            and isinstance(tree_hash, str) and _HEX_ID_RE.fullmatch(tree_hash)
            and isinstance(clean, bool)):
        return None
    return TreeId(commit=commit, tree=tree_hash, clean=clean)


def _warn(name: str, exc: Exception) -> None:
    emit(f"skipped the damaged record {name} ({error_text(exc)})")


def iter_runs(store: Path) -> Iterator[RunMeta]:
    """Yield each run of ``store``, newest first by the run ID.

    A run with no meta file does not exist. A damaged meta file is skipped,
    with one warning on standard error for each file.
    """
    runs = Path(store) / RUNS
    try:
        names = [p.name for p in runs.iterdir()]
    except FileNotFoundError:
        return
    except OSError as exc:
        emit(f"the history folder {RUNS} cannot be read ({error_text(exc)}). No run is read.")
        return
    ids = sorted((n[: -len(META_SUFFIX)] for n in names if n.endswith(META_SUFFIX)), reverse=True)
    for run_id in ids:
        if not is_run_id(run_id):
            continue
        name = f"{run_id}{META_SUFFIX}"
        try:
            meta = _meta_from(run_id, json.loads(_read(runs / name)))
        except FileNotFoundError:
            continue  # pruned while the list was read
        except (OSError, ValueError, TypeError) as exc:
            _warn(name, exc)
            continue
        yield meta


def load_tests(store: Path, run_id: str) -> RunData | None:
    """Return the tests of the run ``run_id``, or None when the run has no tests file.

    A damaged tests file gives None, with one warning on standard error.
    """
    name = f"{check_id(run_id)}{TESTS_SUFFIX}"
    try:
        raw = json.loads(gzip.decompress(_read(Path(store) / RUNS / name)))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, EOFError, zlib.error) as exc:
        _warn(name, exc)
        return None
    try:
        tests = tuple(_case_from(case) for case in raw["tests"])
        seconds = raw.get("seconds_reported")
        if not isinstance(raw["runner"], str) or not (seconds is None or _is_number(seconds)):
            raise DamagedRecordError("the runner or the reported seconds have the wrong type")
        return RunData(runner=raw["runner"], tests=tests, seconds_reported=seconds)
    except (KeyError, TypeError, AttributeError, DamagedRecordError) as exc:
        _warn(name, exc)
        return None


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _hash_value(name: str, value):
    """A hash that is not 64 hex characters reads as None, so seen never matches it. For ``inputs_sha``
    it reads as ``INPUTS_INVALID``: there None means "no --input", and "unavailable" stays."""
    if isinstance(value, str) and _SHA256_RE.fullmatch(value) or name == "inputs_sha" and value in (
            None, INPUTS_UNAVAILABLE):
        return value
    return INPUTS_INVALID if name == "inputs_sha" else None


def _case_dict(case: CaseResult) -> dict:
    """One test for a tests file. An empty ``state_counts`` is left out, so a file of one state per ID is as before."""
    value = dataclasses.asdict(case)
    if not case.state_counts:
        del value["state_counts"]
    return value


def _case_from(case: dict) -> CaseResult:
    """One test of a tests file. A field of the wrong type makes the file damaged."""
    values = {k: case.get(k) for k in _CASE_FIELDS}
    # A record of a version with no count holds one test for each ID (ruling 38).
    values["count"] = case.get("count", 1)
    values["state_counts"] = _state_counts_from(case.get("state_counts", []), values["count"])
    ok = (isinstance(values["id"], str)
          and (values["file"] is None or isinstance(values["file"], str))
          and (values["seconds"] is None or _is_number(values["seconds"]))
          and values["state"] in STATES
          and (values["failure_type"] is None or isinstance(values["failure_type"], str))
          and isinstance(values["attempts"], int) and not isinstance(values["attempts"], bool)
          and isinstance(values["count"], int) and not isinstance(values["count"], bool) and values["count"] >= 1)
    if not ok:
        raise DamagedRecordError("a test has a field of the wrong type")
    return CaseResult(**values)


def _state_counts_from(value, count) -> tuple[tuple[str, int], ...]:
    """The ``state_counts`` of a stored test: pairs of a state and a count, which sum to ``count`` (R3-5)."""
    if value == []:
        return ()
    ok = (isinstance(value, list) and all(isinstance(pair, list) and len(pair) == 2 and pair[0] in STATES
                                          and isinstance(pair[1], int) and not isinstance(pair[1], bool)
                                          and pair[1] >= 1 for pair in value)
          and sum(pair[1] for pair in value) == count)
    if not ok:
        raise DamagedRecordError("a test has state counts of the wrong form")
    return tuple((state, number) for state, number in value)


def run_ids(store: Path) -> set[str]:
    """Return the ID of each run that has a meta file in ``store``."""
    return record_ids(Path(store) / RUNS)


def record_ids(folder: Path) -> set[str]:
    """Return the ID of each record (a run or a collection) that has a meta file in ``folder``."""
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return set()
    return {name[: -len(META_SUFFIX)] for name in names
            if name.endswith(META_SUFFIX) and is_run_id(name[: -len(META_SUFFIX)])}
