"""The text and the JSON of the views ``profile`` and ``history`` (``jacked tests profile``, ``jacked tests history``).

A pure move from ``views`` (round 3 of the Task 2 fixes, when ``views``
passed 400 lines). ``views`` computes each result; this module renders it.
"""

from __future__ import annotations

import json

from jacked.testdiet.model import (
    NO_START,
    NO_VERDICT,
    clean_text,
    one_line,
    or_text,
)
from jacked.testdiet.views import NO_RUN


def _num(value) -> str:
    """A number as text. None is empty, never zero."""
    if value is None:
        return ""
    return f"{value:.3f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)


#: The text for a time that no record holds. It is never 0.
NO_TIME = "no time recorded"
#: The text for a table cell with no seconds.
NO_TIME_CELL = "no time"


def _time(value, missing: str = NO_TIME) -> str:
    """A time as text, or ``missing`` when the record holds no time."""
    return missing if value is None else _num(value)


def _time_range(low, high) -> str:
    """A min-max range of times. A side that no record holds reads ``no time recorded``."""
    if low is None and high is None:
        return NO_TIME
    return f"{_time(low)}-{_time(high)}"


def recorded_count(value, missing: int, runs: int) -> str:
    """A count that only some runs hold: ``K``, ``K (M not recorded)`` or ``not recorded (N runs)``."""
    if value is None:
        return f"not recorded ({runs} {'run' if runs == 1 else 'runs'})"
    return _num(value) + (f" ({missing} not recorded)" if missing else "")


def _hidden(count: int, what: str) -> list[str]:
    return [f"  {_num(count)} more {what} are not shown. --json shows all rows."] if count else []


def render_profile(result: dict) -> str:
    """The text output of ``profile``. Each table shows the rows that ``hidden_rows`` does not hide."""
    lines = list(result["notes"])
    lines.append(f"run: {one_line(result['run'])} started {or_text(result['started'], NO_START)}, "
                 f"kind {one_line(result['kind']) or 'not given'}, "
                 f"verdict {or_text(result['verdict'], NO_VERDICT)}")
    lines.append(f"test seconds: {_time(result['total_test_seconds'])}")
    if result["tests_without_seconds"]:
        lines.append(f"tests with no seconds in the report: {_num(result['tests_without_seconds'])}")
    if result["file_count"] is not None:
        half = result["files_for_half"]
        if half is not None:
            share = f"{_num(half)} of {_num(result['file_count'])}"
        elif result["total_test_seconds"] is None:
            share = NO_TIME
        else:
            # The record holds the times, and each one is 0: there is no time to split.
            some_unknown = any(r["seconds"] is None for r in result["files"])
            share = "every file with a time took 0 seconds" if some_unknown else "every file took 0 seconds"
        lines.append(f"files that hold half the seconds: {share}")
    if result["setup_share"] is not None:
        lines.append(f"setup share: {_num(result['setup_share'])}")
    lines.append("files (seconds, tests, file):")
    rows = result["files"][:len(result["files"]) - result["hidden_rows"]["files"]]
    lines += [f"  {_time(r['seconds'], NO_TIME_CELL):>10} {_num(r['tests']):>6} "
              f"{one_line(r['file']) or '(no file)'}"
              for r in rows]
    lines += _hidden(result["hidden_rows"]["files"], "files")
    lines.append("tests (seconds, test ID):")
    rows = result["tests"][:len(result["tests"]) - result["hidden_rows"]["tests"]]
    lines += [f"  {_time(r['seconds'], NO_TIME_CELL):>10} {one_line(r['id'])}" for r in rows]
    lines += _hidden(result["hidden_rows"]["tests"], "tests")
    if result["repeats"]:
        lines.append("repeat runs of one tree and one command on this machine "
                     "(runs, wall min-max, test seconds min-max, tree, command):")
        for r in result["repeats"]:
            lines.append(f"  {_num(r['runs'])} runs, wall {_time_range(r['wall_min'], r['wall_max'])}, "
                         f"test seconds {_time_range(r['test_seconds_min'], r['test_seconds_max'])}, "
                         f"{r['tree'][:12]} {r['command_sha'][:12]}")
    else:
        lines.append("repeat runs: no tree and command has two runs on this machine.")
    return clean_text("\n".join(lines))


def render_history(result: dict) -> str:
    """The text output of ``history``. The last line gives the size of the store.

    A store with no run gives one line and the size line.
    """
    size_bytes = result["size_bytes"]
    size_text = "the folder cannot be read" if size_bytes is None else f"{_num(size_bytes)} bytes"
    size_line = [f"size of the history: {size_text}"]
    if result["store_runs"] == 0:
        return clean_text("\n".join([NO_RUN, *size_line]))
    lines = list(result["notes"])
    span = "all runs" if result["days"] is None else f"the runs of the last {_num(result['days'])} days"
    lines.append(f"{span}: {_num(result['runs'])}, with the kind full: {_num(result['labelled_full_runs'])}")
    lines.append("verdicts: " + ", ".join(f"{k} {_num(v)}" for k, v in result["verdicts"].items()))
    counts = result["failing_counts"]
    lines.append("failing tests in each run with a report, newest first: "
                 + (" ".join(_num(n) for n in counts) or "no run with a report"))
    lines.append("trees that passed one command two times or more:")
    lines += [f"  {_num(r['runs'])} runs, tree {r['tree'][:12]}, command {r['command_sha'][:12]}"
              for r in result["repeated_green"]] or ["  none"]
    lines.append("failing sets:")
    for s in result["failing_sets"]:
        trees = recorded_count(s["trees"], s["trees_unknown"], s["runs"])
        branch = recorded_count(s["on_default_branch"], s["on_default_branch_unknown"], s["runs"])
        lines.append(f"  {_num(s['runs'])} runs, trees: {trees}, on the default branch: {branch}, "
                     f"first {or_text(s['first'], NO_START)}, last {or_text(s['last'], NO_START)}, "
                     f"set {s['sig'][:12]}:")
        lines += [f"    {one_line(test_id)}" for test_id in s["ids"]]
    if not result["failing_sets"]:
        lines.append("  none")
    lines.append("flaky tests (runs, test ID):")
    lines += [f"  {_num(r['runs']):>4} {one_line(r['id'])}" for r in result["flaky"]] or ["  none"]
    if result["other_machines"]:
        lines.append("other machines in the history (use --machine LABEL): "
                     + ", ".join(result["other_machines"]))
    lines += size_line
    return clean_text("\n".join(lines))


def to_json(result: dict) -> str:
    """The JSON output of a view: every row, no machine identity."""
    return json.dumps(result, indent=1, sort_keys=True)
