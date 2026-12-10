"""wait.py server life (C2): exit 4 on --timeout, exit 3 when the page server is gone, whole lines only."""

from __future__ import annotations

import json

import pytest

from tests.unit.skills.test_show_me_manifest import SCRIPTS  # noqa: F401  (puts the scripts on sys.path)

import wait  # noqa: E402


def line(text: str = "x") -> str:
    return json.dumps({"key": "k", "round": 1, "fields": {"else": text}}) + "\n"


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "page.json").write_text(json.dumps({"schema": {"key": "k", "round": 1}}), encoding="utf-8")
    return tmp_path


def test_a_timeout_exits_4_with_no_answer_yet(folder, capsys):
    """A timeout was a refusal (exit 2), so the agent could not tell 'keep waiting' from 'broken'."""
    assert wait.main([str(folder), "--timeout", "0.01"]) == 4
    assert "no answer yet" in capsys.readouterr().err


def test_a_closed_round_exits_3(folder, capsys):
    """wait.py blocked forever on a round rounds.py had already closed."""
    (folder / "closed").write_text("", encoding="utf-8")
    assert wait.main([str(folder)]) == 3
    assert "the round is closed" in capsys.readouterr().err


def test_a_server_that_goes_away_mid_wait_ends_the_wait(folder):
    """With no timeout, wait.py waited forever after the page server exited."""
    (folder / "server.json").write_text("{}", encoding="utf-8")

    def sleep(seconds):
        (folder / "server.json").unlink()

    with pytest.raises(wait.ServerGone):
        wait.wait_for(folder / "answers.log", 0, "k", 1, sleep=sleep)


def test_a_send_that_landed_before_the_close_still_wins(folder):
    """An answer already in the log was dropped for 'server gone' when the round closed right after it."""
    (folder / "answers.log").write_text(line("last"), encoding="utf-8")
    (folder / "closed").write_text("", encoding="utf-8")
    count, record = wait.wait_for(folder / "answers.log", 0, "k", 1, sleep=lambda s: None)
    assert count == 1 and record["fields"]["else"] == "last"


def test_a_line_still_being_written_is_not_counted(folder):
    """A half-written last line was read as the newest answer and refused as 'not JSON'."""
    log = folder / "answers.log"
    whole = line("second")
    log.write_text(line("first") + whole[:10], encoding="utf-8")

    def sleep(seconds):
        log.write_text(line("first") + whole, encoding="utf-8")

    count, record = wait.wait_for(log, 1, "k", 1, sleep=sleep)
    assert count == 2 and record["fields"]["else"] == "second"
