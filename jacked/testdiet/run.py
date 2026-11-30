"""Run a gate command, record the run, and return the exit code of the gate.

``run_gate`` returns the exit code of the gate command. A recorder error
never changes that code: each step of the recorder is guarded, the error is
logged and one line goes to standard error. Only ``strict`` changes the
code, and only for a conflict (exit code 0 and failures in the report).

The order of ``run_gate``: read the tree; hash the typed command; make the
report folder when an argument holds ``{junit}``; start the child; wait;
read the report; remove the report folder; read the tree a second time;
write the record.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from jacked.public_errors import os_error_reason
from jacked.testdiet import history, machine, pytest_rootdir, reports, run_tree, summary, tree
from jacked.testdiet.cleanup import remove_tree_quietly
from jacked.testdiet.treelookup import TreeLookup
from jacked.testdiet.model import SCHEMA, RunMeta, TreeId, emit
from jacked.testdiet.process import EXIT_INTERRUPTED, GATE, Child, Signals, Stopped, start_and_wait
from jacked.testdiet.record import (INPUTS_UNAVAILABLE, LOCAL, NO_DATA_REPAIR, check_options, guard, now_utc,
                                    repeat_notice)
from jacked.testdiet.treefiles import TreeView

logger = logging.getLogger(__name__)

#: The line before the gate when the run has no report source.
#: The ends of a failed-step line: what the failure costs.
NOT_RECORDED = "The run is not recorded."
NO_PROOF = "This run cannot prove a tree."
NO_REPORT_SOURCE = ("the command has no {junit} argument, and the run has no --junit option. "
                    "So the run has no report, and it cannot prove a tree. " + NO_DATA_REPAIR)


def _load() -> float | None:
    """The 1-minute load average, or None where the system does not give it."""
    try:
        return round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        return None


def _child_cpu() -> float | None:
    """The processor seconds of the waited-for child processes, or None on Windows."""
    try:
        import resource
    except ImportError:
        return None
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


@dataclass(frozen=True)
class GateOptions:
    """The options of one wrapped run. ``run_gate`` gives the meaning of each one."""

    junit: tuple[str, ...] = ()
    inputs: tuple[str, ...] = ()
    kind: str | None = None
    label: str | None = None
    runner: str | None = None
    strict: bool = False
    child: Child = GATE


def run_gate(argv: Sequence[str], *, cwd: Path, junit: Sequence[str] = (), inputs: Sequence[str] = (),
             kind: str | None = None, label: str | None = None, runner: str | None = None,
             strict: bool = False, child: Child = GATE) -> int:
    """Run the gate command ``argv`` in ``cwd``, record the run, and return the exit code of the gate.

    ``junit`` holds globs of reports at fixed paths. A match is read only when
    it is new or its content changed during the run. ``inputs`` holds globs of
    files that the gate reads and that git does not see; their fingerprint
    goes into the record. A relative glob starts at the top of the work tree.
    An argument that holds ``{junit}`` gets the path of a private report file
    in its place. ``kind`` is "full" or "targeted", a label for the views;
    ``jacked tests ids`` accepts only a run of the kind full.

    A bad ``kind``, ``label`` or ``runner`` raises ``ValueError`` before the
    gate starts. Outside a git repository the gate runs and nothing is
    recorded. ``strict`` returns 1 for a conflict. A SIGTERM or a SIGHUP at
    any point goes to the gate while it runs; after it stops, the recorder
    skips its remaining steps, still writes the record, and removes its
    temporary folders. ``child`` sets the environment and the priority of
    the gate (``jacked tests run`` passes its machine turn).
    """
    argv = [str(arg) for arg in argv]
    if not argv:
        raise ValueError("the gate command is empty")
    check_options(kind, label, runner)
    options = GateOptions(tuple(junit), tuple(inputs), kind, label, runner, strict, child)
    signals = Signals()
    signals.install()
    try:
        return _run_gate(argv, Path(cwd), signals, options)
    except KeyboardInterrupt:
        if signals.code is not None:
            return signals.code  # the gate is done: its exit code stays the result
        emit("the run got an interrupt before the gate started. The gate did not run, and the run "
             "is not recorded.")
        return EXIT_INTERRUPTED
    finally:
        signals.restore()


def _run_gate(argv: list[str], cwd: Path, signals: Signals, options: GateOptions) -> int:
    """The steps of one run, in order. A stop after the gate still writes the record."""
    state = _Run(argv, cwd, signals, options)
    if not state.find_store():
        return _run_unrecorded(state)
    try:
        state.prepare()
        state.wait()
        try:
            state.read_after()
        except Stopped as stop:
            emit(f"the run got signal {stop.args[0]} after the gate stopped. The recorder skips its "
                 "other steps and writes the record.")
            state.write_once()
            return state.code
        except KeyboardInterrupt:
            # The gate is done. An interrupt now stops only the recorder, as a SIGTERM does. The
            # record has no tree after the gate, so it cannot prove a tree, as the line says.
            emit("the run got an interrupt after the gate stopped. The recorder skips its other steps "
                 "and writes the record, which cannot prove a tree. The exit code is the code of the gate.")
            state.changed, state.meta, state.written = None, None, False
            state.write_once()
            return state.code
        return state.finish()
    finally:
        state.cleanup()


def _run_unrecorded(state: _Run) -> int:
    """Run the gate with no record (no work tree, or no store)."""
    report_dir, _report, child_argv = _placeholder(state.argv)
    try:
        return start_and_wait(child_argv, state.cwd, state.signals, state.opt.child)
    finally:
        if report_dir is not None:
            remove_tree_quietly(report_dir)


class _Run:
    """What the steps of one run have read so far. A stop keeps the values that are read."""

    def __init__(self, argv: list[str], cwd: Path, signals: Signals, options: GateOptions) -> None:
        self.argv, self.cwd, self.signals, self.opt = argv, cwd, signals, options
        self.clock0 = time.monotonic()
        self.top: Path | None = None
        self.store: Path | None = None
        self.objects: Path | None = None
        self.report_dir: Path | None = None
        self.report: Path | None = None
        self.child_argv = argv
        self.before: TreeId | None = None
        self.folder: str | None = None
        self.sha: str | None = None
        self.inputs_sha: str | None = None
        self.fixed_before: dict | None = {}
        self.started = self.load_start = self.load_end = self.cpu_start = self.cpu_end = None
        self.code, self.wall = 0, 0.0
        self.data = self.changed = self.inputs_changed = None
        self.meta: RunMeta | None = None
        self.written = False
        self.run_id: str | None = None  # one ID for each run: a rebuilt meta replaces the same files

    def find_store(self) -> bool:
        self.top = guard("find the work tree", lambda: run_tree.top_or_none(self.cwd), None, then=NOT_RECORDED)
        if self.top is None:
            return False
        self.store = guard("find the store", lambda: tree.store_dir(self.top), None, then=NOT_RECORDED)
        return self.store is not None  # the guard line said why, and that the run is not recorded

    def prepare(self) -> None:
        """The steps before the gate: the tree, the command identity, the inputs and the reports."""
        opt, top = self.opt, self.top
        self.objects = guard("make a temporary folder",
                             lambda: Path(tempfile.mkdtemp(prefix="jacked-objects-")), None)
        self.before = guard("read the tree", lambda: run_tree.read_tree(self.cwd, self.objects), None, then=NO_PROOF)
        self.folder = guard("find the gate folder", lambda: tree.work_folder(self.cwd), None, then=NO_PROOF)
        # No folder, no command identity: such a run can never prove a tree.
        self.sha = tree.command_sha(self.argv, folder=self.folder) if self.folder is not None else None
        self.inputs_sha = guard("hash the input files", lambda: run_tree.hash_inputs(top, opt.inputs),
                                INPUTS_UNAVAILABLE if opt.inputs else None, then=NO_PROOF)
        self.report_dir, self.report, self.child_argv = _placeholder(self.argv)
        if not opt.junit and not any(reports.JUNIT_PLACEHOLDER in arg for arg in self.argv):
            emit(NO_REPORT_SOURCE)
        # None (not empty) when the hash step fails: then no fixed report is read,
        # because an old report must not become this run.
        self.fixed_before = guard("hash the fixed reports", lambda: reports.hash_fixed(top, opt.junit),
                                  None, then="No --junit report is read.") if opt.junit else {}

    def wait(self) -> None:
        """Start the gate and wait for it."""
        self.started, self.load_start = now_utc(), _load()
        self.cpu_start = guard("read the processor time", _child_cpu, None)
        clock = time.monotonic()
        self.code = start_and_wait(self.child_argv, self.cwd, self.signals, self.opt.child)
        self.wall = time.monotonic() - clock
        self.cpu_end = guard("read the processor time", _child_cpu, None)
        self.load_end = _load()

    def read_after(self) -> None:
        """The steps after the gate. A SIGTERM or a SIGHUP raises ``Stopped`` only in this window."""
        opt, top = self.opt, self.top
        try:
            self.signals.raise_ok = True
            if self.signals.stopped is not None:
                raise Stopped(self.signals.stopped)
            self.data = guard("read the report",
                              lambda: reports.read_reports(self.lookup(), reports.ReportInputs(
                                  self.report, opt.junit, self.fixed_before, opt.runner)),
                              None, then="The run has no test data.")
            if self.report_dir is not None:
                remove_tree_quietly(self.report_dir)
                self.report_dir = None
            after = guard("read the tree", lambda: run_tree.read_tree(self.cwd, self.objects, quiet=self.before is None),
                          None, then=NO_PROOF)
            self.changed = run_tree.tree_changed(self.before, after)
            self.inputs_changed = guard("hash the input files again",
                                        lambda: run_tree.inputs_changed(top, opt.inputs, self.inputs_sha), None,
                                        then=NO_PROOF)
            if self.changed:
                guard("list the changed paths", lambda: run_tree.print_changes(self.cwd, self.before, after, self.objects),
                      None)
            self.rootdir_check()
            # No stop from here on: a signal between the tests file and the meta
            # file, or after write_run, would leave an orphan or a second record.
            self.signals.raise_ok = False
            guard("write the record", self.write, None, then=NOT_RECORDED)
        finally:
            self.signals.raise_ok = False

    def rootdir_check(self) -> None:
        """Ruling 51: a full pytest run on a clean tree gets the rootdir check of collect, with the same line.

        The run is recorded as it is, because the gate result and its tree do
        not change (``seen`` and the history read it). ``jacked tests ids``
        refuses the run as a ref with the same line.
        """
        data, before = self.data, self.before
        runner = self.opt.runner or (data.runner if data else None)
        if self.opt.kind != "full" or runner != "pytest" or data is None or before is None or not before.clean:
            return
        test_ids = [case.id for case in data.tests]
        line = guard("check the pytest rootdir",
                     lambda: pytest_rootdir.run_problem(self.top, before.tree, self.folder or ".", test_ids), None)
        if line is not None:
            emit(line)

    def lookup(self) -> TreeLookup:
        """The lookup of the report read. A gate in a folder below the top gets the view of the recorded tree.

        So a pytest gate whose rootdir is that folder records the IDs of its
        listing: the view proves each file in the recorded tree, the path of
        the gate folder first (``treelookup.TreeLookup``).
        """
        if self.before is None or self.folder in (None, "."):
            return TreeLookup(self.top)
        return TreeLookup(self.top, TreeView(self.top, self.before.tree, self.folder, self.objects))

    def spent(self) -> float:
        """The time of the recorder itself: the run so far, less the gate."""
        return max(0.0, time.monotonic() - self.clock0 - self.wall)

    def build(self) -> RunMeta:
        data, opt, before = self.data, self.opt, self.before
        return RunMeta(
            id=self._id(), started=self.started, source="run",
            wall_seconds=round(self.wall, 3), exit_code=self.code, verdict=history.verdict_of(self.code, data),
            kind=opt.kind, label=opt.label, runner=opt.runner or (data.runner if data else None),
            command_sha=self.sha, inputs_sha=self.inputs_sha, machine=LOCAL, machine_id=machine.machine_id(),
            tree=before, tree_changed=self.changed,
            on_default_branch=(tree.on_default_branch(self.cwd, before)
                               if before and self.signals.stopped is None else None),
            counts=history.counts_of(data), seconds_reported=data.seconds_reported if data else None,
            load_start=self.load_start, load_end=self.load_end,
            child_cpu_seconds=(round(self.cpu_end - self.cpu_start, 3)
                               if self.cpu_start is not None and self.cpu_end is not None else None),
            failing=history.failing_of(data), flaky=history.flaky_of(data),
            failing_sig=history.failing_signature(data.tests) if data else None,
            folder=self.folder, schema=SCHEMA, test_seconds=history.sum_test_seconds(data),
            interrupted=self.signals.interrupted, inputs_changed=self.inputs_changed,
        )

    def _id(self) -> str:
        self.run_id = self.run_id or history.new_run_id()
        return self.run_id

    def write(self) -> RunMeta:
        """Write the record, then print the repeat notice. One meta for each run."""
        meta = self.meta = self.build()
        notice = guard("read the earlier records", lambda: repeat_notice(self.store, meta), None)
        self.written = _write_record(self.store, meta, self.data, self.spent())
        if notice:
            # jacked built each line, and each stored value in it went through one_line.
            for line in notice.split("\n"):
                emit(line)
        return meta

    def write_once(self) -> None:
        """After a stop: write the record when it is not written. A second write replaces the same files."""
        if not self.written:
            guard("write the record", self._build_and_write, None, then=NOT_RECORDED)

    def _build_and_write(self) -> None:
        meta = self.meta = self.meta or self.build()
        self.written = _write_record(self.store, meta, self.data, self.spent())

    def finish(self) -> int:
        """The exit code: the code of the gate, or 1 for a conflict with ``strict``."""
        data, code = self.data, self.code
        verdict = self.meta.verdict if self.meta is not None else guard(
            "find the verdict", lambda: history.verdict_of(code, data), None)
        if verdict != "conflict":
            return code
        failing = summary.failing_tests(data)  # tests, not IDs (R3-13)
        tests = "test" if failing == 1 else "tests"
        suite = data.suite_failures if data is not None else 0
        at_suite = f", and {suite} that only a suite counts" if suite else ""
        emit(f"the gate returned 0, but the report holds failures ({failing} failed or error {tests}"
             f"{at_suite}). "
             + ("--strict makes the exit code 1." if self.opt.strict else
                "This run is not a pass, and seen does not accept it. Give --strict to get exit 1."))
        return 1 if self.opt.strict else code

    def cleanup(self) -> None:
        if self.report_dir is not None:
            remove_tree_quietly(self.report_dir)
        if self.objects is not None:
            remove_tree_quietly(self.objects)


def _placeholder(argv: list[str]) -> tuple[Path | None, Path | None, list[str]]:
    """The report folder, the report path and the child argv. A folder that cannot be made is logged."""
    return reports.placeholder(argv, lambda: guard("make the report folder", reports.make_report_folder, None,
                                                   then="The gate gets {junit} as typed, so the run has no report."))


def _write_record(store: Path, meta: RunMeta, data, recorder: float) -> bool:
    """Write the record and print the closing line. A store that cannot be written gives one line.

    ``recorder`` is the time of the recorder itself in seconds: the run so far, less the gate.
    """
    try:
        history.write_run(store, meta, data)
    except OSError as exc:
        logger.debug("write_run: the store cannot be written", exc_info=True)
        emit(f"cannot write the history store {store} ({os_error_reason(exc)}), so the run is not "
             "recorded. A sandbox that makes the .git folder read-only gives this error.")
        return False
    emit(f"recorded {meta.id}, verdict {meta.verdict}, recorder {recorder:.1f} s.")
    return True
