"""Where the test time of the agent sessions on this machine goes.

``jacked tests load`` replays every test run in the Claude Code transcripts
under ``~/.claude/projects`` (the main sessions and their subagents):

- A run counts only when a test runner is the program that a command segment
  invokes (``jacked.testdiet.runners``).
- A foreground run starts no earlier than the result before it in its
  transcript, because calls written in one message run one after another,
  and it ends at its tool result. A background run starts when its launch
  returns and ends at the task notification that carries its tool-use id.
- The runner's own summary line gives the test count and the runner's own
  seconds. A run is full when it ran at least half of the largest count seen
  for that project and runner. Wall time minus the runner's seconds is an
  upper bound on start-up.

The report holds numbers only. Commands appear only with ``longest``, and
they can hold paths. The module uses the standard library only, so
``scripts/load_replay.py`` can run it from a checkout.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from jacked.testdiet.runners import is_parallel, runs_in

#: The window of the report when no --since is given.
DEFAULT_DAYS = 90
#: A run is full when it ran this share of the largest count of its project and runner...
FULL_SHARE = 0.5
#: ...and that largest count is at least this: a suite this small has no targeted runs worth telling apart.
MIN_SUITE = 50

_PYTEST = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)\b[^\n]*? in ([\d.]+)s")
_COUNTS = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)\b")
_BUN = re.compile(r"Ran (\d+) tests? across \d+ files?\. \[([\d.]+)(ms|s)\]")
_VITEST_N = re.compile(r"Tests\s+[^\n]*\((\d+)\)")
_VITEST_T = re.compile(r"Duration\s+([\d.]+)(ms|s)")
_NOTE_ID = re.compile(r"<tool-use-id>(toolu_[A-Za-z0-9_]+)</tool-use-id>")
_WRAPPED = re.compile(r"\bjacked(?:\.exe)?\"?\s+tests\s+run\b")


def summary(text: str) -> tuple[int | None, float | None]:
    """(tests, runner seconds) from a runner's own summary line, or (None, None).

    >>> summary("....\\n12 passed, 3 skipped in 4.50s\\n")
    (15, 4.5)
    >>> summary(" 9 pass\\n 0 fail\\nRan 9 tests across 2 files. [812.00ms]")
    (9, 0.812)
    >>> summary("no summary here")
    (None, None)
    """
    lines = [ln for ln in text.splitlines() if _PYTEST.search(ln)]
    if lines:
        last = lines[-1]
        return sum(int(n) for n, _ in _COUNTS.findall(last)), float(_PYTEST.search(last).group(3))
    found = _BUN.search(text)
    if found:
        return int(found.group(1)), float(found.group(2)) / (1000 if found.group(3) == "ms" else 1)
    count, took = _VITEST_N.search(text), _VITEST_T.search(text)
    if count and took:
        return int(count.group(1)), float(took.group(1)) / (1000 if took.group(2) == "ms" else 1)
    return None, None


def _ts(entry: dict) -> datetime | None:
    raw = entry.get("timestamp")
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")) if isinstance(raw, str) else None
    except ValueError:
        return None


def _blocks(entry: dict) -> list[dict]:
    """The content blocks of a transcript entry. A task notification is a queue entry with top-level text."""
    if entry.get("type") == "queue-operation" and isinstance(entry.get("content"), str):
        return [{"type": "text", "text": entry["content"]}]
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)] if isinstance(content, list) else []


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict))


def _new_run(block: dict, when: datetime, path: Path, project: str) -> dict | None:
    given = block.get("input") or {}
    cmd = str(given.get("command", ""))
    if "--collect-only" in cmd or "--version" in cmd:
        return None
    found = runs_in(cmd)
    if not found:
        return None
    runner, args = found[0]
    return {"start": when, "end": None, "sub": "subagents" in path.parts, "project": project,
            "bg": bool(given.get("run_in_background")), "runner": runner, "parallel": is_parallel(runner, args),
            "wrapped": bool(_WRAPPED.search(cmd)), "tests": None, "runner_s": None,
            "cmd": cmd[:120].replace("\n", " ")}


def _read_file(path: Path, project: str, since: str, runs: dict) -> None:
    """Add the runs of one transcript to ``runs`` and close the ones whose results it holds."""
    last_result = None
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"tool_use"' not in line and '"tool_result"' not in line and "<tool-use-id>" not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            when = _ts(entry)
            if when is None or when.isoformat() < since:
                continue
            for block in _blocks(entry):
                kind = block.get("type")
                if kind == "tool_use" and block.get("name") in ("Bash", "PowerShell"):
                    run = _new_run(block, when, path, project)
                    if run is not None:
                        runs[block.get("id")] = run
                elif kind == "tool_result" and block.get("tool_use_id") in runs:
                    _close(runs[block["tool_use_id"]], block, when, last_result)
                elif kind == "text" and "<tool-use-id>" in block.get("text", ""):
                    for tid in _NOTE_ID.findall(block["text"]):
                        if tid in runs and runs[tid]["bg"] and runs[tid]["end"] is None:
                            runs[tid]["end"] = when
                if kind == "tool_result":
                    last_result = when if last_result is None else max(last_result, when)


def _close(run: dict, block: dict, when: datetime, last_result: datetime | None) -> None:
    if run["bg"]:
        run["start"] = when  # the launch returned: the run is under way
        return
    if last_result is not None and last_result > run["start"]:
        run["start"] = last_result
    run["end"] = when
    run["tests"], run["runner_s"] = summary(_result_text(block))


def collect(root: Path, since: str) -> list[dict]:
    """Every timed test run in the transcripts under ``root`` since the ISO date ``since``."""
    runs: dict[str, dict] = {}
    for path in root.rglob("*.jsonl"):
        parts = path.parts
        project = parts[parts.index("projects") + 1] if "projects" in parts else path.parent.name
        try:
            _read_file(path, project, since, runs)
        except OSError:
            continue
    timed = [r for r in runs.values() if r["end"] and r["end"] >= r["start"]]
    _size(timed)
    return timed


def _size(timed: list[dict]) -> None:
    biggest: dict[tuple[str, str], int] = defaultdict(int)
    for run in timed:
        if run["tests"]:
            key = (run["project"], run["runner"])
            biggest[key] = max(biggest[key], run["tests"])
    for run in timed:
        run["wall"] = (run["end"] - run["start"]).total_seconds()
        top = biggest[(run["project"], run["runner"])]
        if run["tests"] is None:
            run["size"] = "full?" if run["bg"] else "unknown"
        else:
            run["size"] = "full" if top >= MIN_SUITE and run["tests"] >= FULL_SHARE * top else "targeted"


def hours(runs: list[dict]) -> float:
    """The wall hours of ``runs``.

    >>> hours([{"wall": 1800.0}, {"wall": 1800.0}])
    1.0
    """
    return sum(r["wall"] for r in runs) / 3600


def overlap(runs: list[dict]) -> tuple[float, float, int]:
    """Seconds with any run, seconds with two or more, and the peak count.

    >>> from datetime import datetime as d
    >>> a = {"start": d(2026, 1, 1, 0, 0, 0), "end": d(2026, 1, 1, 0, 0, 10)}
    >>> b = {"start": d(2026, 1, 1, 0, 0, 5), "end": d(2026, 1, 1, 0, 0, 20)}
    >>> overlap([a, b])
    (20.0, 5.0, 2)
    """
    events = sorted([(r["start"], 1) for r in runs] + [(r["end"], -1) for r in runs], key=lambda e: (e[0], e[1]))
    level = peak = 0
    prev = None
    busy: Counter = Counter()
    for when, delta in events:
        if prev is not None and level > 0:
            busy[min(level, 5)] += (when - prev).total_seconds()
        level += delta
        peak = max(peak, level)
        prev = when
    return sum(busy.values()), sum(v for k, v in busy.items() if k >= 2), peak


def _is_full(run: dict) -> bool:
    return run["size"] in ("full", "full?")


def report_lines(timed: list[dict], longest: int = 0) -> list[str]:
    """The report of ``collect``: the lines ``jacked tests load`` prints."""
    lines = [f"timed test runs: {len(timed)}; wall hours: {hours(timed):.1f}; "
             f"with a runner summary: {sum(1 for r in timed if r['tests'] is not None)}"]
    wrapped = [r for r in timed if r["wrapped"]]
    lines.append(f"through jacked tests run: {len(wrapped)} runs, {hours(wrapped):.1f} h "
                 f"({100 * hours(wrapped) / max(hours(timed), 1e-9):.0f}% of the hours)")
    for section in (_by_who, _by_length, _full_by_length, _outside_clock, _contention, _projects):
        lines.append("")
        lines.extend(section(timed))
    if longest:
        lines += ["", f"the {longest} longest runs:"]
        for run in sorted(timed, key=lambda r: -r["wall"])[:longest]:
            lines.append(f"  {run['wall'] / 60:6.1f}m {'sub ' if run['sub'] else 'main'} {run['size']:8} "
                         f"tests={run['tests']} {run['cmd']}")
    return lines


def _by_who(timed: list[dict]) -> list[str]:
    cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for run in timed:
        cells[("subagent" if run["sub"] else "main", run["size"])].append(run)
    lines = ["hours by who and size:"]
    for key, rs in sorted(cells.items(), key=lambda kv: -hours(kv[1])):
        lines.append(f"  {'/'.join(key):20} runs={len(rs):6} hours={hours(rs):6.1f} "
                     f"mean_s={hours(rs) * 3600 / len(rs):7.1f}")
    return lines


def _banded(title: str, timed: list[dict], bands, keep: Callable[[dict], bool]) -> list[str]:
    lines = [title]
    for low, high, name in bands:
        rs = [r for r in timed if keep(r) and low <= r["wall"] < high]
        subs = [r for r in rs if r["sub"]]
        lines.append(f"  {name:7} runs={len(rs):6} hours={hours(rs):6.1f} "
                     f"from_subagents={len(subs):5} subagent_hours={hours(subs):5.1f}")
    return lines


def _by_length(timed: list[dict]) -> list[str]:
    bands = ((0, 10, "<10s"), (10, 60, "10-60s"), (60, 300, "1-5m"), (300, 900, "5-15m"), (900, 1e9, ">15m"))
    return _banded("hours by run length:", timed, bands, lambda r: True)


def _full_by_length(timed: list[dict]) -> list[str]:
    bands = ((0, 60, "<1m"), (60, 300, "1-5m"), (300, 1e9, ">=5m"))
    return _banded("full runs by length (a small repository's whole suite can take seconds):", timed, bands, _is_full)


def _outside_clock(timed: list[dict]) -> list[str]:
    summed = [r for r in timed if r["runner_s"] is not None and not r["bg"]]
    outside = sorted(max(0.0, r["wall"] - r["runner_s"]) for r in summed)
    if not outside:
        return ["outside the runner's own clock: no run has a runner summary"]
    return [f"outside the runner's own clock (start-up, plus any permission wait or chained command, so an "
            f"upper bound): {sum(outside) / 3600:.1f} h of {hours(summed):.1f} h; "
            f"median {outside[len(outside) // 2]:.1f}s per run"]


def _contention(timed: list[dict]) -> list[str]:
    total, two_plus, peak = overlap(timed)
    parallel = [r for r in timed if r["parallel"]]
    _p_total, p_two, p_peak = overlap(parallel)
    return [f"wall time with a test running: {total / 3600:.1f} h; two or more at once: {two_plus / 3600:.1f} h "
            f"({100 * two_plus / max(total, 1):.0f}%); peak at once: {peak}",
            f"runs that spread over the cores (-n, or a runner that does by default): {len(parallel)}, "
            f"{hours(parallel):.1f} h; two or more of them at once: {p_two / 3600:.1f} h; peak at once: {p_peak}"]


def _projects(timed: list[dict]) -> list[str]:
    by_project: dict[str, list[dict]] = defaultdict(list)
    for run in timed:
        by_project[run["project"]].append(run)
    lines = ["top projects:"]
    for name, rs in sorted(by_project.items(), key=lambda kv: -hours(kv[1]))[:8]:
        lines.append(f"  {name[-32:]:32} runs={len(rs):5} hours={hours(rs):5.1f} "
                     f"full={sum(_is_full(r) for r in rs):4} from_subagents={sum(r['sub'] for r in rs):5}")
    return lines


def default_projects_dir() -> Path:
    """``~/.claude/projects``: where Claude Code keeps the session transcripts."""
    return Path.home() / ".claude" / "projects"


def default_since(today: date | None = None) -> str:
    """The first day of the default window: ``DEFAULT_DAYS`` before ``today``.

    >>> default_since(date(2026, 11, 30))
    '2026-09-01'
    """
    return ((today or date.today()) - timedelta(days=DEFAULT_DAYS)).isoformat()


def check_since(value: str) -> str:
    """``value`` when it is a date written YYYY-MM-DD; else ValueError, because a string compare would drop every run.

    >>> check_since("2026-09-01")
    '2026-09-01'
    >>> check_since("2026-9-1")
    Traceback (most recent call last):
    ValueError: give the date as YYYY-MM-DD, not '2026-9-1'
    """
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError(f"give the date as YYYY-MM-DD, not {value!r}")
