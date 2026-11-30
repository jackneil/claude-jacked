"""Where the test time of Claude Code sessions goes on this machine.

A stopgap until ``jacked tests load`` exists (docs/plans/2026-11-30-test-load.html).
It reads the session transcripts under ``~/.claude/projects`` (the main
sessions and their subagents) and replays every test run:

- A run counts only when a test runner is the program that a command segment
  invokes. A command that only mentions one (grep, git, ``jacked tests seen``,
  an install) does not count.
- A foreground run ends at its tool result. A background run ends at the task
  notification that carries its tool-use id.
- The runner's own summary line gives the test count and the runner's own
  seconds. A run is full when it ran at least half of the largest count seen
  for that project and runner; wall time minus the runner's seconds is the
  start-up cost.

It prints numbers only, never a command, unless ``--longest N`` asks for the
longest runs. Python 3.10 or newer, standard library only.

Usage::

    python3 scripts/test_load_replay.py [projects dir] [--since YYYY-MM-DD] [--longest N]
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

SPLIT = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")
WRAPPER_OPTS_WITH_VALUE = {"--project", "--directory", "--with", "--python", "--package", "--group", "-p"}
PYTEST = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)\b[^\n]*? in ([\d.]+)s")
COUNTS = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)\b")
BUN = re.compile(r"Ran (\d+) tests? across \d+ files?\. \[([\d.]+)(ms|s)\]")
VITEST_N = re.compile(r"Tests\s+[^\n]*\((\d+)\)")
VITEST_T = re.compile(r"Duration\s+([\d.]+)(ms|s)")
NOTE_ID = re.compile(r"<tool-use-id>(toolu_[A-Za-z0-9_]+)</tool-use-id>")
# Runners that spread over every core unless told otherwise.
PARALLEL_BY_DEFAULT = {"jest", "vitest", "go test", "cargo test", "cargo nextest", "playwright test"}


def _base(token: str) -> str:
    """The program name of a token, without its folder, quotes or Windows suffix.

    >>> _base('"C:/Users/x/.conda/envs/a/python.exe"')
    'python'
    """
    name = re.split(r"[\\/]", token.strip("\"'"))[-1].lower()
    return name[:-4] if name.endswith((".exe", ".cmd", ".bat")) else name


def runner_of(segment: str) -> tuple[str, list[str]] | None:
    """Return (runner, args) when the segment runs a test runner, else None.

    >>> runner_of("uv run --project C:/x python -m pytest -n auto tests")[0]
    'pytest'
    >>> runner_of("grep -rn pytest tests") is None
    True
    >>> runner_of("npx vitest run src/a.test.ts")[0]
    'vitest'
    >>> runner_of("jacked tests seen -- uv run python -m pytest") is None
    True
    >>> runner_of("jacked tests run --kind full -- uv run python -m pytest tests")[0]
    'pytest'
    >>> runner_of("bun test libs/a.spec.ts")
    ('bun test', ['libs/a.spec.ts'])
    """
    toks = segment.split()
    while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
        toks = toks[1:]
    changed = True
    while toks and changed:
        changed = False
        first = _base(toks[0])
        if first == "jacked" and toks[1:3] == ["tests", "run"] and "--" in toks:
            toks = toks[toks.index("--") + 1:]
            changed = True
        elif first in ("uv", "poetry", "pdm", "hatch", "rye") and len(toks) > 1 and toks[1] == "run":
            toks = toks[2:]
            while toks and toks[0].startswith("-"):
                opt = toks.pop(0)
                if opt in WRAPPER_OPTS_WITH_VALUE and toks:
                    toks.pop(0)
            changed = True
        elif first in ("npx", "pnpx", "bunx", "timeout", "nice", "env", "command", "exec", "time"):
            toks = toks[1:]
            while toks and (toks[0].startswith("-") or re.match(r"^\d+[smh]?$", toks[0])):
                toks = toks[1:]
            changed = True
        elif first.startswith("python") and len(toks) > 2 and toks[1] == "-m":
            toks = toks[2:]
            changed = True
        elif first.startswith("python") and len(toks) > 1 and toks[1] in ("-I", "-u", "-B"):
            toks = [toks[0]] + toks[2:]
            changed = True
    if not toks:
        return None
    first, rest = _base(toks[0]), toks[1:]
    if first in ("pytest", "py.test"):
        return "pytest", rest
    if first in ("vitest", "jest"):
        return first, rest
    if first in ("npm", "pnpm", "yarn", "bun") and rest:
        if rest[0] == "test":
            return f"{first} test", rest[1:]
        if rest[0] == "run" and len(rest) > 1 and rest[1].startswith("test"):
            return f"{first} test", rest[2:]
        if rest[0] == "exec" and len(rest) > 1 and _base(rest[1]) in ("vitest", "jest"):
            return _base(rest[1]), rest[2:]
    if first == "go" and rest[:1] == ["test"]:
        return "go test", rest[1:]
    if first == "cargo" and rest[:1] in (["test"], ["nextest"]):
        return f"cargo {rest[0]}", rest[1:]
    if first == "playwright" and rest[:1] == ["test"]:
        return "playwright test", rest[1:]
    return None


def summary(text: str) -> tuple[int | None, float | None]:
    """(tests, runner seconds) from a runner's own summary line, or (None, None).

    >>> summary("....\\n12 passed, 3 skipped in 4.50s\\n")
    (15, 4.5)
    >>> summary(" 9 pass\\n 0 fail\\nRan 9 tests across 2 files. [812.00ms]")
    (9, 0.812)
    >>> summary("no summary here")
    (None, None)
    """
    lines = [ln for ln in text.splitlines() if PYTEST.search(ln)]
    if lines:
        last = lines[-1]
        return sum(int(n) for n, _ in COUNTS.findall(last)), float(PYTEST.search(last).group(3))
    found = BUN.search(text)
    if found:
        return int(found.group(1)), float(found.group(2)) / (1000 if found.group(3) == "ms" else 1)
    count, took = VITEST_N.search(text), VITEST_T.search(text)
    if count and took:
        return int(count.group(1)), float(took.group(1)) / (1000 if took.group(2) == "ms" else 1)
    return None, None


def _ts(entry: dict) -> datetime | None:
    raw = entry.get("timestamp")
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None
    except ValueError:
        return None


def _blocks(entry: dict) -> list[dict]:
    # A task notification is a queue entry with its text at the top level.
    if entry.get("type") == "queue-operation" and isinstance(entry.get("content"), str):
        return [{"type": "text", "text": entry["content"]}]
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)]


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict))


def collect(root: Path, since: str) -> list[dict]:
    """Every timed test run in the transcripts under ``root`` since ``since``."""
    runs: dict[str, dict] = {}
    for path in root.rglob("*.jsonl"):
        parts = path.parts
        project = parts[parts.index("projects") + 1] if "projects" in parts else path.parent.name
        try:
            handle = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Calls written in one message run one after another, so a run can
        # start no earlier than the result before it in the same transcript.
        last_result = None
        with handle:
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
                        given = block.get("input") or {}
                        cmd = str(given.get("command", ""))
                        found = next((f for f in (runner_of(s) for s in SPLIT.split(cmd)) if f), None)
                        if not found or "--collect-only" in cmd or "--version" in cmd:
                            continue
                        flags = " ".join(found[1])
                        runs[block.get("id")] = {
                            "start": when, "end": None, "sub": "subagents" in parts, "project": project,
                            "bg": bool(given.get("run_in_background")), "runner": found[0],
                            "parallel": bool(re.search(r"(?:^|\s)-n\s*(?:auto|logical|[2-9]|\d\d)", flags))
                            or found[0] in PARALLEL_BY_DEFAULT,
                            "tests": None, "runner_s": None, "cmd": cmd[:120].replace("\n", " "),
                        }
                    elif kind == "tool_result" and block.get("tool_use_id") in runs:
                        run = runs[block["tool_use_id"]]
                        if run["bg"]:
                            run["start"] = when  # the launch returned: the run is under way
                        else:
                            if last_result is not None and last_result > run["start"]:
                                run["start"] = last_result
                            run["end"] = when
                            run["tests"], run["runner_s"] = summary(_result_text(block))
                    if kind == "tool_result":
                        last_result = when if last_result is None else max(last_result, when)
                    elif kind == "text" and "<tool-use-id>" in block.get("text", ""):
                        for tid in NOTE_ID.findall(block["text"]):
                            if tid in runs and runs[tid]["bg"] and runs[tid]["end"] is None:
                                runs[tid]["end"] = when
    timed = [r for r in runs.values() if r["end"] and r["end"] >= r["start"]]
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
            run["size"] = "full" if top >= 50 and run["tests"] >= 0.5 * top else "targeted"
    return timed


def _hours(runs: list[dict]) -> float:
    """The wall hours of ``runs``.

    >>> _hours([{"wall": 1800.0}, {"wall": 1800.0}])
    1.0
    """
    return sum(r["wall"] for r in runs) / 3600


def _overlap(runs: list[dict]) -> tuple[float, float, int]:
    """Seconds with any run, seconds with two or more, and the peak count.

    >>> from datetime import datetime as d
    >>> a = {"start": d(2026, 1, 1, 0, 0, 0), "end": d(2026, 1, 1, 0, 0, 10)}
    >>> b = {"start": d(2026, 1, 1, 0, 0, 5), "end": d(2026, 1, 1, 0, 0, 20)}
    >>> _overlap([a, b])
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


def report(timed: list[dict], longest: int) -> None:
    hours = _hours
    print(f"timed test runs: {len(timed)}; wall hours: {hours(timed):.1f}; with a runner summary: "
          f"{sum(1 for r in timed if r['tests'] is not None)}")
    print("\nhours by who and size:")
    cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for run in timed:
        cells[("subagent" if run["sub"] else "main", run["size"])].append(run)
    for key, rs in sorted(cells.items(), key=lambda kv: -hours(kv[1])):
        print(f"  {'/'.join(key):20} runs={len(rs):6} hours={hours(rs):6.1f} mean_s={hours(rs) * 3600 / len(rs):7.1f}")
    print("\nhours by run length:")
    for low, high, name in ((0, 10, "<10s"), (10, 60, "10-60s"), (60, 300, "1-5m"), (300, 900, "5-15m"), (900, 1e9, ">15m")):
        rs = [r for r in timed if low <= r["wall"] < high]
        print(f"  {name:7} runs={len(rs):6} hours={hours(rs):6.1f}")
    print("\nfull runs by length (a small repository's whole suite can take seconds):")
    for low, high, name in ((0, 60, "<1m"), (60, 300, "1-5m"), (300, 1e9, ">=5m")):
        rs = [r for r in timed if r["size"] in ("full", "full?") and low <= r["wall"] < high]
        print(f"  {name:5} runs={len(rs):5} hours={hours(rs):5.1f} from_subagents={sum(r['sub'] for r in rs):4} "
              f"subagent_hours={hours([r for r in rs if r['sub']]):5.1f}")
    summed = [r for r in timed if r["runner_s"] is not None and not r["bg"]]
    startup = [max(0.0, r["wall"] - r["runner_s"]) for r in summed]
    if startup:
        print(f"\noutside the runner's own clock (start-up, plus any permission wait or chained command, so an "
              f"upper bound): {sum(startup) / 3600:.1f} h of {hours(summed):.1f} h; median {sorted(startup)[len(startup) // 2]:.1f}s per run")
    total, two_plus, peak = _overlap(timed)
    print(f"\nwall time with a test running: {total / 3600:.1f} h; two or more at once: {two_plus / 3600:.1f} h "
          f"({100 * two_plus / max(total, 1):.0f}%); peak at once: {peak}")
    parallel = [r for r in timed if r["parallel"]]
    p_total, p_two, p_peak = _overlap(parallel)
    print(f"runs that spread over the cores (-n, or a runner that does by default): {len(parallel)}, "
          f"{hours(parallel):.1f} h; two or more of them at once: {p_two / 3600:.1f} h; peak at once: {p_peak}")
    print("\ntop projects:")
    by_project: dict[str, list[dict]] = defaultdict(list)
    for run in timed:
        by_project[run["project"]].append(run)
    for name, rs in sorted(by_project.items(), key=lambda kv: -hours(kv[1]))[:8]:
        print(f"  {name[-32:]:32} runs={len(rs):5} hours={hours(rs):5.1f} "
              f"full={sum(r['size'] in ('full', 'full?') for r in rs):4} from_subagents={sum(r['sub'] for r in rs):5}")
    if longest:
        print(f"\nthe {longest} longest runs:")
        for run in sorted(timed, key=lambda r: -r["wall"])[:longest]:
            print(f"  {run['wall'] / 60:6.1f}m {'sub ' if run['sub'] else 'main'} {run['size']:8} tests={run['tests']} {run['cmd']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", default=str(Path.home() / ".claude" / "projects"))
    parser.add_argument("--since", default="2026-09-01")
    parser.add_argument("--longest", type=int, default=0)
    args = parser.parse_args()
    report(collect(Path(args.root), args.since), args.longest)


if __name__ == "__main__":
    main()
