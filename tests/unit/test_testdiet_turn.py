"""The machine turn of ``jacked tests run``: one full gate at a time, a fair share of cores, nested gates free.

Each test is a way the turn could hurt: two full gates at once, a dead run
counted forever, a lone run given more workers than the runner's default, a
gate inside a gate (jacked's own suite) refused by its own outer run, a lock
folder that cannot be used stopping the gate, or the share never reaching the
gate's environment. Every test gets its own HOME (tests/conftest.py), so the
lock folder is private.
"""

from __future__ import annotations

import errno
import json
import sys

import pytest
from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet import turn
from tests._testdiet import hermetic_git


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
    assert not (turn.turn_dir() / "full.json").exists()  # no line can name a holder that is gone


def test_a_dead_run_is_not_counted_a_lone_run_keeps_the_default_and_a_cap_still_shares(monkeypatch):
    monkeypatch.setattr(turn, "performance_cores", lambda: 6)
    folder = turn.turn_dir()
    folder.mkdir(parents=True)
    (folder / "run-999999.lock").write_bytes(b"")  # no process holds it
    with turn.machine_turn(None, 0, "repo") as env:
        assert turn.WORKERS not in env  # alone: -n auto keeps the runner's own count
    assert not (folder / "run-999999.lock").exists()
    monkeypatch.setenv(turn.WORKERS, "12")  # a cap in the settings env
    with turn.machine_turn(None, 0, "a"), turn.machine_turn(None, 0, "b") as env:
        assert env[turn.WORKERS] == "3"  # the share is lower than the cap


def test_a_stale_run_file_that_another_handle_holds_open_never_stops_the_count():
    # Windows refuses to delete a file another handle has open (a run between its open and its lock).
    folder = turn.turn_dir()
    folder.mkdir(parents=True)
    stale = folder / "run-1-aa.lock"
    stale.write_bytes(b"")
    with open(stale, "rb"):
        assert turn.active_runs(folder, None) == 0


def test_a_filesystem_that_cannot_lock_runs_the_gate_and_leaves_no_run_file(monkeypatch):
    # NFS without lockd: a lock error that is not "held by another" must not read as a taken slot.
    def no_lock(*_args):
        raise OSError(errno.ENOLCK, "no locks")

    if sys.platform == "win32":
        import msvcrt

        monkeypatch.setattr(msvcrt, "locking", no_lock)
    else:
        import fcntl

        monkeypatch.setattr(fcntl, "flock", no_lock)
    for kind in ("full", None):
        with turn.machine_turn(kind, 0, "repo") as env:
            assert env[turn.NESTED] == "1"
    assert not list(turn.turn_dir().glob("run-*.lock"))


def test_a_gate_inside_a_gate_takes_no_turn(monkeypatch):
    with turn.machine_turn("full", 0, "outer"):
        monkeypatch.setenv(turn.NESTED, "1")
        with turn.machine_turn("full", 0, "inner") as env:  # the outer run holds the slot: no refusal
            assert turn.WORKERS not in env


def test_cli_run_gives_the_gate_its_turn_and_fails_fast_when_the_slot_is_taken(tmp_path, monkeypatch):
    hermetic_git(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "env.json"
    script = (f"import json, os; json.dump({{k: os.environ.get(k) for k in ({turn.NESTED!r}, {turn.WORKERS!r})}}, "
              f"open({str(out)!r}, 'w'))")
    result = CliRunner().invoke(main, ["tests", "run", "--", sys.executable, "-c", script], catch_exceptions=False)
    assert result.exit_code == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {turn.NESTED: "1", turn.WORKERS: None}

    with turn.machine_turn("full", 0, "holder"):
        result = CliRunner().invoke(main, ["tests", "run", "--kind", "full", "--", sys.executable, "-c", "pass"],
                                    catch_exceptions=False)
    assert result.exit_code == turn.EXIT_BUSY
    assert "--wait SECONDS" in result.output + result.stderr


def test_a_lock_folder_that_cannot_be_used_never_stops_the_gate(tmp_path, monkeypatch):
    hermetic_git(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    blocker = tmp_path / "a-file"
    blocker.write_bytes(b"")
    monkeypatch.setattr(turn, "turn_dir", lambda: blocker / "jacked-tests")  # a sandbox that blocks ~/.claude
    result = CliRunner().invoke(main, ["tests", "run", "--kind", "full", "--", sys.executable, "-c",
                                       "raise SystemExit(3)"], catch_exceptions=False)
    assert result.exit_code == 3
    assert "takes no machine turn" in result.output + result.stderr
