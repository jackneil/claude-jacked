"""``jacked tests load``: the replay of the test runs in the session transcripts.

The replay was wrong three times before it was right: a background run lost
its end (its notification is a queue entry, not a message), a foreground run
started at its call instead of after the result before it, and a gate was
sized by its arguments instead of by the runner's own count. One synthetic
transcript tree holds each of those shapes, and the command is read end to end.
"""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import load


def _use(tid: str, when: str, command: str, *, background: bool = False) -> dict:
    given = {"command": command, **({"run_in_background": True} if background else {})}
    return {"type": "assistant", "timestamp": when,
            "message": {"content": [{"type": "tool_use", "id": tid, "name": "Bash", "input": given}]}}


def _result(tid: str, when: str, text: str) -> dict:
    return {"type": "user", "timestamp": when,
            "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]}}


def _write(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")


def _tree(root: Path) -> Path:
    projects = root / "projects"
    main_log = projects / "C--repo" / "s1.jsonl"
    _write(main_log, [
        # Three calls in one message run one after another: the gate starts at 00:00:30, not 00:00:00.
        _use("toolu_01", "2026-10-01T00:00:00Z", "uv run python -m pytest tests/unit/test_a.py"),
        _use("toolu_02", "2026-10-01T00:00:00Z", "grep -rn pytest tests"),
        _use("toolu_03", "2026-10-01T00:00:00Z", "python -X utf8 -m pytest -n auto tests"),
        _result("toolu_01", "2026-10-01T00:00:30Z", "3 passed in 1.00s"),
        _result("toolu_02", "2026-10-01T00:00:30Z", "tests/x.py: pytest"),
        _result("toolu_03", "2026-10-01T00:01:30Z", "100 passed in 55.00s"),
        # A background gate: it starts when its launch returns and ends at the notification queue entry.
        _use("toolu_04", "2026-10-01T00:02:00Z", "uv run python -m pytest -n auto tests", background=True),
        _result("toolu_04", "2026-10-01T00:02:01Z", "Command running in background with ID: b1"),
        {"type": "queue-operation", "timestamp": "2026-10-01T00:04:01Z",
         "content": "<task-notification><tool-use-id>toolu_04</tool-use-id></task-notification>"},
    ])
    _write(projects / "C--repo" / "s1" / "subagents" / "agent-1.jsonl", [
        _use("toolu_05", "2026-10-01T00:05:00Z", "pytest tests"),
        _result("toolu_05", "2026-10-01T00:06:00Z", "90 passed, 2 skipped in 50.00s"),
    ])
    return projects


def test_load_times_sizes_and_attributes_each_run(tmp_path):
    runs = {r["cmd"]: r for r in load.collect(_tree(tmp_path), "2026-09-01")}
    assert len(runs) == 4  # grep is not a run
    targeted = runs["uv run python -m pytest tests/unit/test_a.py"]
    assert (targeted["wall"], targeted["size"], targeted["sub"]) == (30.0, "targeted", False)
    gate = runs["python -X utf8 -m pytest -n auto tests"]
    assert (gate["wall"], gate["size"], gate["parallel"]) == (60.0, "full", True)
    background = runs["uv run python -m pytest -n auto tests"]
    assert (background["wall"], background["size"]) == (120.0, "full?")
    sub = runs["pytest tests"]
    assert (sub["sub"], sub["size"], sub["tests"]) == (True, "full", 92)


def test_load_command_prints_numbers_only(tmp_path):
    # A fixed --since: the default window moves with the calendar, and the fixture runs are of 2026-10-01.
    result = CliRunner().invoke(main, ["tests", "load", "--since", "2026-09-01", "--projects", str(_tree(tmp_path))],
                                catch_exceptions=False)
    assert result.exit_code == 0
    assert "timed test runs: 4;" in result.output
    assert "subagent/full" in result.output
    assert "pytest" not in result.output  # no command unless --longest asks
