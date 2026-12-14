"""The baseline of a ledger: the recorded run that proves the start tree, and the state of each test in it.

The baseline is the run ``baseline_run`` of the history store. It proves
the base tree when ``record.proves`` accepts it for its own identity (the
tree ``base_tree`` and the command ``gate_command_sha``), its tree is clean,
and ``record.seen_answer`` for that identity gives a run: the newest run of
the identity decides. The rule is the rule of ``seen``, never a copy.

``load_baseline`` reads the baseline from the store. ``jacked tests ids``
reads it there. At each batch where the store and the evidence of HEAD
differ, it writes what the checks read as the baseline evidence of the run
folder (``baseline_file``). ``ledger verify``
of a ledger in the work tree reads that evidence from HEAD (ruling 53), so
it needs no history store.
"""

from __future__ import annotations

import functools
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from jacked.testdiet import baseline_file, deadtarget, history, privacy, public_words, record, store
from jacked.testdiet.ledger_model import BASELINE_MARKS, CUTS, SHA256_RE, Check, LedgerError, has_text, is_hex
from jacked.testdiet.model import RunMeta, TreeId, error_text, one_line


@dataclass(frozen=True)
class Baseline:
    """The baseline run and what the checks read of it: each case, and each other recorded run of the base tree.

    ``cases`` holds (test ID, state, file) of each case of the run, in the
    order of the record. ``others`` holds (run ID, ((test ID, state), ...))
    of each other recorded run of the base tree, any command, any machine
    (the dead-target check). ``states`` and ``files`` come from ``cases``.
    """

    run_id: str
    runner: str | None
    folder: str | None
    commit: str
    cases: tuple[tuple[str, str, str | None], ...]
    others: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()

    @functools.cached_property
    def states(self) -> dict[str, tuple[str, ...]]:
        """The states of the cases of each test ID."""
        found: dict[str, tuple[str, ...]] = {}
        for test_id, state, _ in self.cases:
            found[test_id] = (*found.get(test_id, ()), state)
        return found

    @functools.cached_property
    def files(self) -> dict[str, str | None]:
        """The file of each test ID: the file of its first case."""
        found: dict[str, str | None] = {}
        for test_id, _, file in self.cases:
            found.setdefault(test_id, file)
        return found


def load_baseline(store_path: Path, ledger: Mapping, runs: Sequence[RunMeta]) -> tuple[Baseline | None, str]:
    """Return the baseline of ``ledger`` from the store, or None and the reason, as one line.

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
    others = []
    for other in runs:
        if other.tree is None or other.tree.tree != base_tree or other.id == meta.id:
            continue
        found = history.load_tests(store_path, other.id)
        if found is not None:
            others.append((other.id, tuple((case.id, case.state) for case in found.tests)))
    return Baseline(run_id=meta.id, runner=meta.runner, folder=meta.folder, commit=meta.tree.commit,
                    cases=tuple((case.id, case.state, case.file) for case in data.tests), others=tuple(others)), ""


def needs_evidence(value: Mapping) -> bool:
    """True when a row of the ledger ``value`` needs the baseline (``BASELINE_MARKS``), so it needs the evidence.

    A ledger of retain and tier rows needs none.

    >>> needs_evidence({"rows": [{"mark": "retain"}]}), needs_evidence({"rows": [{"mark": "delete"}]})
    (False, True)
    """
    rows = value.get("rows")
    return isinstance(rows, list) and any(isinstance(row, Mapping) and row.get("mark") in BASELINE_MARKS
                                          for row in rows)


@dataclass(frozen=True)
class EvidencePlace:
    """Where ``write_evidence`` reads the baseline and writes its evidence.

    ``store`` is the history store, ``top`` the top of the work tree and
    ``folder`` the run folder. ``runs`` is the one read of the store, or
    None to read it. ``found`` is the baseline that the caller has read
    (``ids`` reads it in ``reconcile``), or None to read it here.
    """

    store: Path
    top: Path
    folder: str
    runs: Sequence[RunMeta] | None = None
    found: Baseline | None = None


def write_evidence(where: EvidencePlace, value: dict, *, when_changed: bool = False) -> tuple[bool, str | None]:
    """Write the baseline evidence of the ledger ``value`` to its run folder, and its SHA-256 to ``value``.

    ``jacked tests ids`` and ``jacked tests ledger baseline`` call it. The
    evidence is what the checks read of the baseline run of the store
    (``load_baseline``), so ``ledger verify`` needs no store.
    ``when_changed`` (``ids``) compares it with the evidence of HEAD first:
    when the two are the same and the ledger holds their SHA-256, it writes
    nothing. So after an ``ids``, the store and the evidence agree. It gives
    (True when it wrote the evidence, None), or (False, the one line of the
    cause); then it writes nothing.
    """
    found, reason = where.found, ""
    if found is None:
        runs = store.read_runs(where.store) if where.runs is None else where.runs
        found, reason = load_baseline(where.store, value, runs)
    if found is None:
        return False, f"{reason}, so the baseline evidence cannot be written"
    data = baseline_file.evidence_bytes(baseline_file.to_evidence(found, value))
    sha = hashlib.sha256(data).hexdigest()
    if when_changed and value.get("baseline_sha") == sha and baseline_file.head_bytes(where.top, where.folder) == data:
        return False, None
    public = public_words.public_host_words(where.top, value.get("base_tree"), privacy.machine_values().host)
    line = baseline_file.private_line(data, full=True, public=public)
    if line is not None:
        return False, line
    try:
        baseline_file.write_evidence(Path(where.top), where.folder, data)
    except (LedgerError, OSError) as exc:
        return False, f"the baseline evidence cannot be written ({error_text(exc)})"
    value["baseline_sha"] = sha
    return True, None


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
    if check.folder is not None:
        # A ledger of a run folder: the baseline evidence of HEAD, so verify needs no history store (ruling 53).
        fields, reason = baseline_file.head_evidence(check)
        base = None if fields is None else Baseline(**fields)
    else:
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
    for run_id, cases in check.baseline.others:
        for test_id, state in cases:
            if test_id not in targets or test_id in found:
                continue
            if _ran((state,)) or (targets[test_id][1] and state != "skipped"):
                found[test_id] = (run_id, state)
    for test_id, (run_id, state) in sorted(found.items()):
        check.add(targets[test_id][0], f"the test {one_line(test_id)} is {one_line(state)} in the recorded run "
                                       f"{run_id}; a dead-target cut needs a test that never passed, and a "
                                       "skipped test that stays skipped in each run")
