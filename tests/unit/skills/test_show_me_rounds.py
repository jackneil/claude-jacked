"""rounds.py (AC9): the append-only round record and how it folds."""

from __future__ import annotations

import doctest
import json
from pathlib import Path

import pytest

import tests.unit.skills.test_show_me_manifest  # noqa: F401  (puts the scripts folder on sys.path)

import rounds  # noqa: E402

CWD = "C:/work/project" if Path("C:/").exists() else "/work/project"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    folder = tmp_path / "show-me-home"
    monkeypatch.setenv("SHOW_ME_HOME", str(folder))
    return folder


def run(*argv: str) -> int:
    return rounds.main(list(argv))


def add(key="plan", rnd="1", item="item-1", session="sess-1", cwd=CWD, home="passerjack"):
    args = ["add", "--key", key, "--round", rnd, "--home", home, "--dir", "/tmp/r", "--cwd", cwd]
    if item:
        args += ["--item-id", item]
    if session:
        args += ["--session-id", session]
    assert run(*args) == 0


def state(key="plan", rnd=1, cwd=CWD) -> dict:
    return rounds.fold(rounds.read_events())[rounds.round_id(cwd, key, rnd)]


def test_the_doctests_pass():
    assert doctest.testmod(rounds).failed == 0


def test_the_record_lives_under_show_me_home(home):
    add()
    assert (home / "rounds.jsonl").is_file()
    event = json.loads((home / "rounds.jsonl").read_text(encoding="utf-8"))
    assert event["event"] == "add" and event["sessionId"] == "sess-1" and event["home"] == "passerjack"
    assert "token" not in json.dumps(event)


def test_the_default_home_is_under_dot_claude(monkeypatch):
    monkeypatch.delenv("SHOW_ME_HOME")
    assert rounds.home_dir().parts[-2:] == (".claude", "show-me")


def test_add_set_target_handled_rebind_and_close_fold():
    add()
    assert run("set-target", "--key", "plan", "--round", "1", "--target", "part:index.html", "--cwd", CWD) == 0
    assert run("handled", "--key", "plan", "--round", "1", "--sent-at", "2026-12-10T10:00:00.000Z", "--cwd", CWD) == 0
    assert run("rebind", "sess-1", "sess-2") == 0
    now = state()
    assert now["target"] == "part:index.html" and now["handledSentAt"] == "2026-12-10T10:00:00.000Z"
    assert now["sessionId"] == "sess-2" and not now["closed"]
    assert run("close", "--key", "plan", "--round", "1", "--cwd", CWD) == 0
    assert state()["closed"]


def test_a_rebind_moves_only_the_rounds_of_the_old_session():
    add(key="a", session="old")
    add(key="b", session="other")
    run("rebind", "old", "new")
    assert state("a")["sessionId"] == "new" and state("b")["sessionId"] == "other"


def test_the_same_key_in_another_folder_is_another_round():
    add(cwd=CWD)
    add(cwd=CWD + "-two", item="item-2")
    run("close", "--key", "plan", "--round", "1", "--cwd", CWD)
    assert state()["closed"] and not state(cwd=CWD + "-two")["closed"]


@pytest.mark.parametrize(("item", "target", "session", "cwd", "found"), [
    ("item-1", "part:index.html", "sess-1", CWD, True),
    ("item-2", "part:index.html", "sess-1", CWD, False),
    ("item-1", "file:abc", "sess-1", CWD, False),
    ("item-1", "part:index.html", "sess-9", CWD, False),
    ("item-1", "part:index.html", "sess-1", CWD + "-other", False),
])
def test_find_matches_item_target_session_and_folder(item, target, session, cwd, found, capsys):
    add()
    run("set-target", "--key", "plan", "--round", "1", "--target", "part:index.html", "--cwd", CWD)
    code = run("find", "--item-id", item, "--target", target, "--session-id", session, "--cwd", cwd)
    assert code == (0 if found else 1)
    if found:
        assert json.loads(capsys.readouterr().out)["key"] == "plan"


def test_find_skips_a_closed_round():
    add()
    run("close", "--key", "plan", "--round", "1", "--cwd", CWD)
    assert run("find", "--item-id", "item-1", "--target", "part:index.html", "--session-id", "sess-1", "--cwd", CWD) == 1


def test_find_accepts_a_round_whose_target_is_not_set_yet():
    add()
    assert run("find", "--item-id", "item-1", "--target", "part:index.html", "--session-id", "sess-1", "--cwd", CWD) == 0


def test_a_handled_round_is_new_only_with_a_newer_send():
    add()
    is_new = lambda *a: run("is-new", "--key", "plan", "--round", "1", "--cwd", CWD, *a)  # noqa: E731
    assert is_new("--sent-at", "2026-12-10T10:00:00.000Z") == 0
    run("handled", "--key", "plan", "--round", "1", "--sent-at", "2026-12-10T10:00:00.000Z", "--cwd", CWD)
    assert is_new("--sent-at", "2026-12-10T10:00:00.000Z") == 1
    assert is_new("--sent-at", "2026-12-10T09:00:00.000Z") == 1
    assert is_new("--sent-at", "2026-12-10T10:05:00.000Z") == 0
    assert is_new("--lines", "1") == 0
    run("handled", "--key", "plan", "--round", "1", "--lines", "2", "--cwd", CWD)
    assert is_new("--lines", "2") == 1 and is_new("--lines", "3") == 0


@pytest.mark.parametrize("command", ["is-new", "handled"])
@pytest.mark.parametrize("value", ["null", "", "yesterday", "2026-12-10"])
def test_a_sent_at_that_is_not_a_time_is_refused(command, value):
    """A draft has no sent-at; "null" must not read as a newer Send."""
    add()
    with pytest.raises(SystemExit) as stop:
        run(command, "--key", "plan", "--round", "1", "--cwd", CWD, "--sent-at", value)
    assert stop.value.code == 2
    assert state()["handledSentAt"] is None


def test_open_lists_this_folders_open_rounds(capsys):
    add(key="a")
    add(key="b")
    add(key="c", cwd=CWD + "-other")
    run("close", "--key", "b", "--round", "1", "--cwd", CWD)
    capsys.readouterr()
    assert run("open", "--cwd", CWD) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["key"] for row in rows] == ["a"]


def test_a_bad_line_in_the_record_is_skipped(home):
    add()
    with (home / "rounds.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("not json\n[1, 2]\n")
    add(key="b")
    assert state("b")["key"] == "b"


def test_handled_for_an_unknown_round_is_refused(capsys):
    assert run("handled", "--key", "nope", "--round", "1", "--lines", "1", "--cwd", CWD) == 2
