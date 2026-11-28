"""The numbers of the report of a test diet run: the control, the saving, the noise, the share of time, the final gate.

Each function here is a rule on data: run data and run records in memory,
with no git and no store read. ``diet_report_command`` reads them and
calls these functions.

The control of the saving is each test that is in both runs, in no row,
and in a file that the branch did not change. ``shared_change`` lists each
changed file that is not the file of a test of a row: a shared fixture, a
setup file, production code. The touched tests are each other test that
has a file. A change of the touched tests is a saving only when its ratio
is below the control ratio by more than the noise; otherwise it is "not
measurable". With no noise measure, the size of the noise is not known, so
the saving is "not measurable" too.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from jacked.testdiet import record
from jacked.testdiet.model import RunData, RunMeta


@dataclass(frozen=True)
class Control:
    """The control of the saving. ``ratio`` is None when no test is in the control.

    ``no_file`` counts the tests of both runs, in no row, whose file is not
    known (a Go or nextest ID): they are in no group, because the branch
    cannot show that their file did not change.
    """

    tests: int
    seconds_before: float | None
    seconds_after: float | None
    ratio: float | None
    shared_change: tuple[str, ...]
    no_file: int = 0
    members: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
    unplaced: frozenset[str] = field(default=frozenset(), compare=False, repr=False)


@dataclass(frozen=True)
class Saving:
    """The touched tests before and after, their ratio, and the verdict ("saving" or "not measurable") with its reason."""

    seconds_before: float | None
    seconds_after: float | None
    ratio: float | None
    verdict: str
    why: str


def seconds_by_test(data: RunData) -> dict[str, float | None]:
    """The seconds of each test ID: the sum of its cases, or None when no case has seconds."""
    found: dict[str, float | None] = {}
    for case in data.tests:
        if case.seconds is not None:
            found[case.id] = (found.get(case.id) or 0.0) + case.seconds
        else:
            found.setdefault(case.id, None)
    return found


def row_tests(ledger: Mapping) -> frozenset[str]:
    """The test IDs that a row names: the ID of each row and each ID of its ``renamed_to``. A keeper is not a row test."""
    found: set[str] = set()
    for row in ledger.get("rows") or ():
        if isinstance(row, Mapping):
            found.add(row.get("id"))
            found.update(name for name in row.get("renamed_to") or () if isinstance(name, str))
    return frozenset(name for name in found if isinstance(name, str))


def _ratio(before: float | None, after: float | None) -> float | None:
    return after / before if before and after is not None else None


def control(runs: tuple[RunData, RunData], ledger: Mapping, changed: frozenset[str],
            files: Mapping[str, str]) -> Control:
    """The control of the base run and the final run. ``files`` maps a test ID to its path from the top.

    ``changed`` holds the paths that the branch changed, with the run files
    left out (ruling 29). A test with no seconds in either run is not in
    the control.

    >>> from jacked.testdiet.model import CaseResult
    >>> def run(*pairs): return RunData("pytest", tuple(CaseResult(i, None, s, "passed", None, 1) for i, s in pairs), None)
    >>> runs = run(("t.py::a", 2.0), ("u.py::b", 1.0)), run(("t.py::a", 3.0), ("u.py::b", 1.0))
    >>> control(runs, {"rows": []}, frozenset({"u.py"}), {"t.py::a": "t.py", "u.py::b": "u.py"}).ratio
    1.5
    """
    before, after = (seconds_by_test(data) for data in runs)
    rows = row_tests(ledger)
    both = (set(before) & set(after)) - rows
    unplaced = frozenset(test_id for test_id in (set(before) | set(after)) - rows if test_id not in files)
    members = frozenset(test_id for test_id in both if test_id in files and files[test_id] not in changed
                        and before[test_id] is not None and after[test_id] is not None)
    sum_before = sum(before[test_id] for test_id in members) if members else None
    sum_after = sum(after[test_id] for test_id in members) if members else None
    row_files = {files[test_id] for test_id in rows if test_id in files}
    return Control(tests=len(members), seconds_before=sum_before, seconds_after=sum_after,
                   ratio=_ratio(sum_before, sum_after), shared_change=tuple(sorted(changed - row_files)),
                   no_file=len(unplaced & both), members=members, unplaced=unplaced)


def saving(runs: tuple[RunData, RunData], ctl: Control, noise: float | None) -> Saving:
    """The saving of the touched tests against the control ``ctl`` and the noise ``noise`` (a fraction, or None).

    A saving needs two things: the touched tests got faster than the
    control by more than the noise, and the run total (the test seconds of
    each test of the run) fell by more than the noise. The second rule
    keeps a cost that moved from a touched test to a kept test (the first
    next user of a shared fixture, for example) from showing as a saving.
    The noise is a spread of whole-run test seconds, so it applies to the
    run total as it is.
    """
    sums, totals = [], []
    for data in runs:
        seconds = seconds_by_test(data)
        touched = [value for test_id, value in seconds.items()
                   if test_id not in ctl.members and test_id not in ctl.unplaced and value is not None]
        sums.append(sum(touched) if touched else None)
        totals.append(sum(value for value in seconds.values() if value is not None))
    before, after = sums[0], sums[1] if sums[1] is not None else (0.0 if sums[0] is not None else None)
    ratio = _ratio(before, after)
    if ctl.ratio is None:
        verdict, why = "not measurable", "no control: no test is in both runs, in no row and in an unchanged file"
    elif ratio is None:
        verdict, why = "not measurable", "the touched tests have no seconds in the baseline"
    elif noise is None:
        verdict, why = "not measurable", "noise not measured"
    elif ratio < ctl.ratio * (1 - noise) and not totals[1] < totals[0] * (1 - noise):
        verdict, why = "not measurable", ("the touched tests got faster, but the run total did not fall by more than "
                                          "the noise: the cost moved to other tests")
    elif ratio < ctl.ratio * (1 - noise):
        verdict, why = "saving", ("the touched tests got faster than the control, and the run total fell, each by "
                                  "more than the noise")
    elif ratio < ctl.ratio:
        verdict, why = "not measurable", "the difference from the control is within the noise"
    else:
        verdict, why = "not measurable", "the touched tests did not get faster than the control"
    return Saving(seconds_before=before, seconds_after=after, ratio=ratio, verdict=verdict, why=why)


def noise_of(runs: Iterable[RunMeta], baseline: RunMeta) -> float | None:
    """The noise: the widest (max - min) / min of the test seconds of the repeat runs of one tree, or None.

    The repeats are the clean, passed runs (``record.ran_clean``; ruling 21:
    no red and no interrupted run) with the gate command, the folder and
    the machine identity of ``baseline``. A tree needs two such runs.
    """
    groups: dict[str, list[float]] = {}
    for meta in runs:
        if (record.ran_clean(meta) is None and meta.command_sha == baseline.command_sha and baseline.command_sha
                and meta.folder == baseline.folder and meta.machine_id and meta.machine_id == baseline.machine_id
                and meta.test_seconds is not None and meta.test_seconds > 0):
            groups.setdefault(meta.tree.tree, []).append(meta.test_seconds)
    spreads = [(max(values) - min(values)) / min(values) for values in groups.values() if len(values) >= 2]
    return max(spreads) if spreads else None


def time_share(ledger: Mapping, base: RunData, files: Mapping[str, str]) -> dict:
    """The share of the baseline test seconds that the done areas cover, and each remaining file, largest first.

    Each file of the baseline that is in no done area is in ``remaining``
    with its count of tests and its seconds (None when no test has
    seconds); the files with no seconds come last. The tests whose file is
    not known are one last entry with the file None. No file is left out.
    """
    done: set[str] = set()
    areas = ledger.get("areas")
    for area in areas.values() if isinstance(areas, Mapping) else ():
        if isinstance(area, Mapping) and area.get("state") == "done":
            done.update(path for path in area.get("files") or () if isinstance(path, str))
    per_file: dict[str | None, list] = {}
    for test_id, seconds in seconds_by_test(base).items():
        entry = per_file.setdefault(files.get(test_id), [0, None])
        entry[0] += 1
        if seconds is not None:
            entry[1] = (entry[1] or 0.0) + seconds
    total = sum(seconds for _, seconds in per_file.values() if seconds is not None)
    covered = sum(seconds for path, (_, seconds) in per_file.items() if path in done and seconds is not None)
    remaining = [{"file": path, "tests": count, "seconds": seconds} for path, (count, seconds) in per_file.items()
                 if path is not None and path not in done]
    remaining.sort(key=lambda e: (e["seconds"] is None, -(e["seconds"] or 0.0), e["file"]))
    if None in per_file:
        count, seconds = per_file[None]
        remaining.append({"file": None, "tests": count, "seconds": seconds})
    return {"covered": covered, "total": total, "share": covered / total if total else None, "remaining": remaining}


def final_gate_problem(baseline: RunMeta, final: RunMeta) -> str | None:
    """Why the run ``final`` is not the final gate of a ledger whose baseline run is ``baseline``, or None.

    The run must prove its own tree (``record.ran_clean``), have a clean
    tree, and have the gate command, folder, inputs fingerprint and machine
    identity of the baseline. Its tree is checked against the chain by the
    caller, modulo the run files, because it differs from the after of the
    last batch in the run folder (CRITICAL 1).
    """
    why = record.ran_clean(final)
    if why is None and not final.tree.clean:
        why = "its tree has changes that are not committed"
    if why is None:
        want = record.Identity(tree=final.tree.tree, command_sha=baseline.command_sha or "",
                               folder=baseline.folder or "", inputs_sha=baseline.inputs_sha,
                               machine_id=baseline.machine_id)
        why = record.identity_gap(final, want)
    return None if why is None else f"the run {final.id} is not the final gate of this ledger: {why}"
