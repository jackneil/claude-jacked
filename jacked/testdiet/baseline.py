"""The baseline of a ledger: the recorded run that proves the start tree, and the state of each test in it.

The baseline is the run ``baseline_run`` of the history store. It proves
the base tree when ``record.proves`` accepts it for its own identity (the
tree ``base_tree`` and the command ``gate_command_sha``), its tree is clean,
and ``record.seen_answer`` for that identity gives a run: the newest run of
the identity decides. The rule is the rule of ``seen``, never a copy.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from jacked.testdiet import deadtarget, history, record, store
from jacked.testdiet.ledger_model import BASELINE_MARKS, CUTS, SHA256_RE, Check, has_text, is_hex
from jacked.testdiet.model import RunMeta, TreeId, one_line


@dataclass(frozen=True)
class Baseline:
    """The baseline run, the states of each test ID in it, and the file of each test ID."""

    meta: RunMeta
    states: dict[str, tuple[str, ...]]
    files: dict[str, str | None]


def load_baseline(store_path: Path, ledger: Mapping, runs: Sequence[RunMeta]) -> tuple[Baseline | None, str]:
    """Return the baseline of ``ledger``, or None and the reason, as one line.

    ``runs`` is the one read of the store (``store.read_runs``).
    """
    run_id = ledger.get("baseline_run")
    if run_id is None:
        return None, "the ledger names no baseline run"
    if not history.is_run_id(run_id):
        return None, "the baseline run is not a run ID"
    meta = store.run_meta(runs, run_id)
    if meta is None:
        return None, "the baseline run is not in the history of this clone"
    base_tree, command = ledger.get("base_tree"), ledger.get("gate_command_sha")
    if not is_hex(base_tree) or not (isinstance(command, str) and SHA256_RE.fullmatch(command)):
        return None, "the baseline run proves no base tree: the ledger has no valid base_tree or gate_command_sha"
    want = record.Identity(tree=base_tree, command_sha=command, folder=meta.folder or "",
                           inputs_sha=meta.inputs_sha, machine_id=meta.machine_id)
    reason = record.proves(meta, want)
    if reason is None and not meta.tree.clean:
        reason = "its tree has changes that are not committed"
    if reason is None:
        answer = record.seen_answer(store_path, TreeId(commit=meta.tree.commit, tree=base_tree, clean=True),
                                    command, folder=want.folder, inputs_sha=want.inputs_sha,
                                    machine_id=want.machine_id, runs=runs)
        reason = None if answer.hit is not None else answer.why or "no run of its identity proves the tree"
    data = history.load_tests(store_path, meta.id) if reason is None else None
    if reason is None and data is None:
        reason = "it has no test data"
    if reason is not None:
        return None, f"the baseline run proves no base tree: {reason}"
    states: dict[str, tuple[str, ...]] = {}
    files: dict[str, str | None] = {}
    for case in data.tests:
        states[case.id] = (*states.get(case.id, ()), case.state)
        files.setdefault(case.id, case.file)
    return Baseline(meta=meta, states=states, files=files), ""


def state_of(states: tuple[str, ...] | None) -> str | None:
    """The state of a test ID: None when it is not there, the state when its cases agree, else "mixed (...)".

    >>> state_of(("passed", "passed")), state_of(("passed", "skipped")), state_of(None)
    ('passed', 'mixed (passed, skipped)', None)
    """
    if not states:
        return None
    found = sorted(set(states))
    return found[0] if len(found) == 1 else f"mixed ({', '.join(found)})"


def check_baseline(check: Check) -> None:
    """Load the baseline when a row needs it, and check the baseline state of each cut and each keeper."""
    needs = [(label, row) for label, row in check.rows if row["mark"] in BASELINE_MARKS]
    if not needs:
        return
    if check.runs is None:
        check.runs = store.read_runs(check.place.store)
    base, reason = load_baseline(check.place.store, check.ledger, check.runs)
    if base is None:
        check.add(None, reason)
        for label, row in needs:
            check.add(label, f"a {row['mark']} row needs a baseline that proves the base tree")
        return
    check_with_baseline(check, base)


def check_with_baseline(check: Check, base: Baseline) -> None:
    """The baseline checks of ``check_baseline`` with a baseline that the caller read (``load_baseline``).

    ``jacked tests ids`` reads the baseline one time for a batch (R2-9), so
    it calls this and not ``check_baseline``.
    """
    check.baseline = base
    if check.runs is None:
        check.runs = store.read_runs(check.place.store)
    for label, row in check.rows:
        if row["mark"] in CUTS:
            _cut_states(check, label, row)
    _skip_history(check)


def _cut_states(check: Check, label: str, row: Mapping) -> None:
    base = check.baseline
    test_id = row["id"]
    state = state_of(base.states.get(test_id))
    shown = one_line(test_id)
    if state is None:
        check.add(label, f"the test {shown} is not in the baseline")
    elif row.get("kind") == "dead-target":
        form = deadtarget.parse_form(row.get("dead_target"), check.place.top)
        if _ran(base.states.get(test_id)):
            check.add(label, f"the test {shown} passed in the baseline, so it is not a dead target: code that does "
                             "not exist cannot make a test pass")
        elif form is not None and form[0] == "skip" and state != "skipped":
            check.add(label, f"the test {shown} is {state} in the baseline; the dead-target form skip needs a test "
                             "that is skipped")
    elif state != "passed":
        check.add(label, f"the test {shown} is {state} in the baseline; a cut needs a test that passed")
    keeper = row.get("keeper")
    if has_text(keeper):
        keeper_state = state_of(base.states.get(keeper))
        if keeper_state != "passed":
            check.add(label, f"the keeper {one_line(keeper)} is {keeper_state or 'not in the baseline'}; a keeper "
                             "must pass in the baseline")


def _ran(states) -> bool:
    """True when a case of the test passed (a flaky test passed too)."""
    return any(state in ("passed", "flaky") for state in states or ())


def _skip_history(check: Check) -> None:
    """A dead-target cut: its test never passed in a recorded run, and a skipped test is skipped in each run.

    Code that does not exist cannot make a test pass. The runs are the runs
    of the base tree (any command, any machine) that hold the ID, other than
    the baseline itself. A pass on an older tree, before the subject was
    deleted, does not count (ruling 9).
    """
    targets = {row["id"]: (label, state_of(check.baseline.states.get(row["id"])) == "skipped")
               for label, row in check.rows if row["mark"] in CUTS and row.get("kind") == "dead-target"}
    found: dict[str, tuple[str, str]] = {}
    if not targets:
        return
    base_tree = check.ledger["base_tree"]
    for meta in check.runs:
        if meta.tree is None or meta.tree.tree != base_tree or meta.id == check.baseline.meta.id:
            continue
        data = history.load_tests(check.place.store, meta.id)
        for case in () if data is None else data.tests:
            if case.id not in targets or case.id in found:
                continue
            if _ran((case.state,)) or (targets[case.id][1] and case.state != "skipped"):
                found[case.id] = (meta.id, case.state)
    for test_id, (run_id, state) in sorted(found.items()):
        check.add(targets[test_id][0], f"the test {one_line(test_id)} is {one_line(state)} in the recorded run "
                                       f"{run_id}; a dead-target cut needs a test that never passed, and a "
                                       "skipped test that stays skipped in each run")
