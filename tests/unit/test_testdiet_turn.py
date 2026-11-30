"""The machine turn of ``jacked tests run``: one full gate at a time, a fair share of cores, nested gates free.

Each test is a way the turn could hurt: two full gates at once, a dead run
counted forever, a gate inside a gate (jacked's own suite) refused by its
own outer run, or the share never reaching the gate's environment. Every
test gets its own HOME (tests/conftest.py), so the lock folder is private.
"""

from __future__ import annotations

import json
import sys

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import turn


@pytest.fixture(autouse=True)
def _outside_a_gate(monkeypatch):
    # This suite may itself run inside a jacked tests run gate.
    monkeypatch.delenv(turn.NESTED, raising=False)
    monkeypatch.delenv(turn.WORKERS, raising=False)


def test_one_full_gate_at_a_time_and_the_second_names_the_first(monkeypatch):
    monkeypatch.setattr(turn, "performance_cores", lambda: 8)
    with turn.machine_turn("full", 0, "repo-a") as env:
        assert env[turn.NESTED] == "1"
        with pytest.raises(turn.SlotBusy, match=r"taken by process \d+ in the folder 'repo-a'"):
            with turn.machine_turn("full", 0, "repo-b"):
                pass
        with turn.machine_turn("targeted", 0, "repo-c") as other:  # a targeted run never waits for the slot
            assert other[turn.WORKERS] == "4"  # 8 cores, one other run active
    with turn.machine_turn("full", 0, "repo-b"):  # released: the next full gate gets it
        pass
    assert not list(turn.turn_dir().glob("run-*.lock"))


def test_a_dead_run_is_not_counted_and_a_set_share_is_kept(monkeypatch):
    monkeypatch.setattr(turn, "performance_cores", lambda: 6)
    folder = turn.turn_dir()
    folder.mkdir(parents=True)
    (folder / "run-999999.lock").write_bytes(b"")  # no process holds it
    with turn.machine_turn(None, 0, "repo") as env:
        assert env[turn.WORKERS] == "6"
    assert not (folder / "run-999999.lock").exists()
    monkeypatch.setenv(turn.WORKERS, "3")
    with turn.machine_turn(None, 0, "repo") as env:
        assert env[turn.WORKERS] == "3"


def test_a_gate_inside_a_gate_takes_no_turn(monkeypatch):
    with turn.machine_turn("full", 0, "outer"):
        monkeypatch.setenv(turn.NESTED, "1")
        with turn.machine_turn("full", 0, "inner") as env:  # the outer run holds the slot: no refusal
            assert turn.WORKERS not in env


def test_cli_run_gives_the_gate_its_turn_and_fails_fast_when_the_slot_is_taken(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "env.json"
    script = (f"import json, os; json.dump({{k: os.environ.get(k) for k in ({turn.NESTED!r}, {turn.WORKERS!r})}}, "
              f"open({str(out)!r}, 'w'))")
    result = CliRunner().invoke(main, ["tests", "run", "--", sys.executable, "-c", script], catch_exceptions=False)
    assert result.exit_code == 0
    seen = json.loads(out.read_text(encoding="utf-8"))
    assert seen[turn.NESTED] == "1" and int(seen[turn.WORKERS]) >= 1

    with turn.machine_turn("full", 0, "holder"):
        result = CliRunner().invoke(main, ["tests", "run", "--kind", "full", "--", sys.executable, "-c", "pass"],
                                    catch_exceptions=False)
    assert result.exit_code == turn.EXIT_BUSY
    assert "full-gate slot of this machine is taken" in result.output + result.stderr
