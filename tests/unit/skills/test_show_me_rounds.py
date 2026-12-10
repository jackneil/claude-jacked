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


@pytest.mark.parametrize(("item", "target", "session", "cwd", "why"), [
    ("item-1", "part:index.html", "sess-1", CWD, None),
    ("item-2", "part:index.html", "sess-1", CWD, "another item"),
    ("item-1", "file:abc", "sess-1", CWD, "another target"),
    ("item-1", "part:index.html", "sess-9", CWD, "another session"),
    ("item-1", "part:index.html", "sess-1", CWD + "-other", "another folder"),
])
def test_find_matches_item_target_session_and_folder(item, target, session, cwd, why, capsys):
    """A miss exited 1 with no word, so the watcher could not tell a foreign press from a broken record."""
    add()
    run("set-target", "--key", "plan", "--round", "1", "--target", "part:index.html", "--cwd", CWD)
    capsys.readouterr()
    code = run("find", "--item-id", item, "--target", target, "--session-id", session, "--cwd", cwd)
    out, err = capsys.readouterr()
    assert code == (0 if why is None else 1)
    if why is None:
        assert json.loads(out)["key"] == "plan" and err == ""
    else:
        assert out == "" and err.strip().endswith(": " + why)


def test_find_skips_a_closed_round_and_says_so(capsys):
    """A press on a closed round exited 1 with no word, so the watcher could not tell it from a foreign one."""
    add()
    run("close", "--key", "plan", "--round", "1", "--cwd", CWD)
    assert run("find", "--item-id", "item-1", "--target", "part:index.html", "--session-id", "sess-1", "--cwd", CWD) == 1
    assert capsys.readouterr().err.strip().endswith(": closed")


def test_find_with_no_round_at_all_says_no_row(capsys):
    """An empty record (wrong SHOW_ME_HOME, wrong folder) must say so instead of a silent exit 1."""
    assert run("find", "--item-id", "i", "--target", "part:index.html", "--session-id", "s", "--cwd", CWD) == 1
    assert capsys.readouterr().err.strip().endswith(": no row")


def test_the_same_session_adding_again_keeps_the_rounds_state():
    """A second add replaced the row: a handled Send came back as new and the target was forgotten."""
    add()
    run("set-target", "--key", "plan", "--round", "1", "--target", "part:index.html", "--cwd", CWD)
    run("handled", "--key", "plan", "--round", "1", "--sent-at", "2026-12-10T10:00:00.000Z", "--cwd", CWD)
    assert run("add", "--key", "plan", "--round", "1", "--home", "passerjack", "--dir", "/tmp/r2", "--cwd", CWD,
               "--item-id", "item-1", "--session-id", "sess-1") == 0
    now = state()
    assert now["target"] == "part:index.html" and now["handledSentAt"] == "2026-12-10T10:00:00.000Z"
    assert Path(now["dir"]) == Path("/tmp/r2").resolve()
    assert run("is-new", "--key", "plan", "--round", "1", "--cwd", CWD, "--sent-at", "2026-12-10T10:00:00.000Z") == 1


def test_another_session_cannot_add_over_an_open_round(capsys):
    """Another session's add took the row over: the owner's finds missed and the other could close it."""
    add()
    capsys.readouterr()
    code = run("add", "--key", "plan", "--round", "1", "--home", "passerjack", "--dir", "/tmp/r", "--cwd", CWD,
               "--item-id", "item-9", "--session-id", "sess-9")
    assert code == 2 and "round already open for another session" in capsys.readouterr().err
    assert state()["sessionId"] == "sess-1" and state()["itemId"] == "item-1"
    assert run("find", "--item-id", "item-1", "--target", "part:index.html", "--session-id", "sess-1", "--cwd", CWD) == 0
    run("close", "--key", "plan", "--round", "1", "--cwd", CWD)
    add(item="item-9", session="sess-9")
    assert state()["sessionId"] == "sess-9" and not state()["closed"]


def test_the_folder_is_stored_resolved_when_it_is_written(tmp_path, monkeypatch, home):
    """A relative --cwd or --dir was resolved when read, against whatever folder the reader ran in."""
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    project.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(project)
    add(cwd=".", item="item-1")
    event = json.loads((home / "rounds.jsonl").read_text(encoding="utf-8"))
    assert event["cwd"] == str(project.resolve()) and event["dir"] == str(Path("/tmp/r").resolve())
    monkeypatch.chdir(elsewhere)
    assert run("find", "--item-id", "item-1", "--target", "t", "--session-id", "sess-1", "--cwd", str(project)) == 0


def test_close_of_a_local_round_writes_the_closed_marker(tmp_path):
    """close only wrote the record, so a local page server kept taking Sends for a closed round."""
    local, board = tmp_path / "local-round", tmp_path / "board-round"
    local.mkdir()
    board.mkdir()
    for key, folder, where in (("a", local, "local"), ("b", board, "passerjack")):
        assert run("add", "--key", key, "--round", "1", "--home", where, "--dir", str(folder), "--cwd", CWD) == 0
        assert run("close", "--key", key, "--round", "1", "--cwd", CWD) == 0
    assert (local / "closed").is_file() and not (board / "closed").exists()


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
@pytest.mark.parametrize("value", ["null", "", "yesterday", "2026-12-10", "2026-12-10T10:00:00Z",
                                   "2026-12-10T10:00:00.000+00:00"])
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


def test_open_with_a_session_id_lists_only_that_sessions_rounds(capsys):
    """The watcher lists its own rounds with --session-id; nothing tested that filter."""
    add(key="mine", session="sess-1")
    add(key="theirs", session="sess-2")
    capsys.readouterr()
    assert run("open", "--cwd", CWD, "--session-id", "sess-1") == 0
    assert [json.loads(line)["key"] for line in capsys.readouterr().out.splitlines()] == ["mine"]


def test_a_bad_line_in_the_record_is_skipped(home):
    add()
    with (home / "rounds.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("not json\n[1, 2]\n")
    add(key="b")
    assert state("b")["key"] == "b"


def test_handled_for_an_unknown_round_is_refused(capsys):
    assert run("handled", "--key", "nope", "--round", "1", "--lines", "1", "--cwd", CWD) == 2
