"""Keep Awake: the request reaches the real operating system, and only the host may change it.

The rules of the keeper itself (times, the stored state, a lost hold) are
doctests of ``jacked.service.keep_awake``. The tests here are the ones a fake
cannot give:

- the Windows call and the macOS program really hold the system awake, read
  back from the system itself;
- the routes refuse a remote browser and never take a real request in a test;
- the app takes the stored hold again when it starts and drops it when it stops.
- the lid cover keeps its rules when the system fails (a refused write, a put-back
  that fails), and the keeper covers the lid with the hold and puts it back at each end.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional

import pytest

from jacked.service import keep_awake, keep_awake_lid

_DISPLAY = 0x2  # ES_DISPLAY_REQUIRED in SystemExecutionState


def _execution_state() -> int:
    """The flags of every power request on this Windows computer (SystemExecutionState)."""
    import ctypes
    from ctypes import wintypes

    call = ctypes.WinDLL("powrprof").CallNtPowerInformation
    call.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG]
    call.restype = ctypes.c_long
    flags = wintypes.ULONG(0)
    assert call(16, None, 0, ctypes.byref(flags), ctypes.sizeof(flags)) == 0
    return flags.value


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows power request")
def test_the_windows_request_shows_in_the_system_execution_state():
    """A request that Windows did not take would leave the flag as it was.

    The display flag is the one to read: on most computers some other program
    holds the system flag all day, and then the system flag proves nothing.
    """
    before = _execution_state()
    hold = keep_awake.WindowsHold(screen=True)
    try:
        assert hold.alive()
        assert _execution_state() & _DISPLAY, "Windows does not count the request"
    finally:
        hold.close()
    assert not hold.alive()
    if not before & _DISPLAY:
        assert not _execution_state() & _DISPLAY, "the request is still counted after close"


def _assertions_of(pid: int) -> str:
    out = subprocess.run(["/usr/bin/pmset", "-g", "assertions"], capture_output=True, text=True, timeout=30).stdout
    return "\n".join(line for line in out.splitlines() if f"pid {pid}(" in line)


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS caffeinate program")
def test_the_mac_hold_shows_in_the_power_assertions():
    """macOS lists the hold by the pid of the caffeinate process, and drops it with that process."""
    import time

    hold = keep_awake.MacHold()
    try:
        pid = hold._process.pid
        deadline = time.monotonic() + 10
        while "PreventUserIdleSystemSleep" not in _assertions_of(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert hold.alive()
        assert "PreventUserIdleSystemSleep" in _assertions_of(pid)
    finally:
        hold.close()
    assert not hold.alive()
    assert _assertions_of(pid) == ""


def _lid_action_by_powercfg() -> Optional[tuple[int, int]]:
    """The lid close action that ``powercfg`` shows for the scheme in use, or None when it shows none.

    The two values are the last ``0x`` numbers of the answer. The words around
    them change with the display language of Windows.
    """
    out = subprocess.run(
        ["powercfg", "/qh", "SCHEME_CURRENT", "SUB_BUTTONS", "LIDACTION"], capture_output=True, text=True, timeout=30
    ).stdout
    values = [int(value, 16) for value in re.findall(r"0x[0-9a-fA-F]{8}", out)]
    return (values[-2], values[-1]) if len(values) >= 2 else None


@pytest.mark.real_lid
@pytest.mark.skipif(sys.platform != "win32", reason="the Windows lid close action")
def test_the_windows_lid_setting_reads_and_writes_what_powercfg_shows():
    """The calls behind the lid cover reach the real setting, and change nothing here.

    The rules of the cover run over a fake. A fake cannot show a wrong GUID or
    a wrong argument type, which would leave every Windows laptop asleep under
    a closed lid. The write puts back the value it read, so a test that dies
    half-way leaves the computer as it was.
    """
    import uuid

    shown = _lid_action_by_powercfg()
    if shown is None:
        pytest.skip("powercfg shows no lid close action on this Windows")
    lid = keep_awake_lid.WindowsLid()
    scheme = lid.active()
    active = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=30).stdout
    assert scheme in active.lower()
    found = lid.read(scheme)
    assert found == shown
    lid.write(scheme, *found)
    assert lid.read(scheme) == found
    with pytest.raises(FileNotFoundError):  # how the restore knows that a scheme is gone
        lid.read(str(uuid.uuid4()))


class _Settings:
    """A settings store. With ``db_path`` it names the folder of the lock file, as the database does."""

    def __init__(self, db_path=None) -> None:
        self.values: dict = {}
        if db_path is not None:
            self.db_path = str(db_path)

    def get_setting(self, key):
        return self.values.get(key)

    def set_setting(self, key, value):
        self.values[key] = value


class _FakeLid:
    """One power scheme, "a", whose lid close action is Sleep on mains and on battery."""

    def __init__(self) -> None:
        self.sides = [1, 1]
        self.calls: list[str] = []

    def active(self):
        return "a"

    def read(self, scheme):
        return tuple(self.sides)

    def write(self, scheme, mains, battery):
        self.calls.append("write")
        self.sides = [old if new is None else new for old, new in zip(self.sides, (mains, battery))]

    def apply(self, scheme):
        self.calls.append("apply")


def test_a_lid_cover_writes_nothing_while_another_jacked_server_holds_the_lid_lock(tmp_path, monkeypatch):
    """Two jacked servers share the stored lid values, and only one may change them at a time.

    Without the lock, one server clears the stored values just after the
    other stored them: the lid stays at "Do nothing" and nothing can put it
    back. The other server is the lock held here, as a second process holds it.
    """
    from jacked.credentials.lease import FileSwitchLease

    monkeypatch.setattr(keep_awake_lid, "_LOCK_WAIT", 0.1)
    store, lid = _Settings(tmp_path / "jacked.db"), _FakeLid()
    cover = keep_awake_lid.LidCover(lambda: lid)
    with FileSwitchLease(tmp_path.joinpath(*keep_awake_lid._LOCK_PATH)).acquire() as held:
        assert held
        assert cover.cover(store) is False
        assert lid.sides == [1, 1] and store.values == {}
    assert cover.cover(store) is True and lid.sides == [0, 0]
    with FileSwitchLease(tmp_path.joinpath(*keep_awake_lid._LOCK_PATH)).acquire() as held:
        assert held
        cover.restore(store)  # the lid goes back without the lock, and the stored values stay for its holder
        assert lid.sides == [1, 1] and json.loads(store.values[keep_awake_lid.LID_KEY]) == {"a": [1, 1]}
    cover.restore(store)
    assert lid.sides == [1, 1] and store.values[keep_awake_lid.LID_KEY] == ""


def test_the_console_end_is_guarded_once_and_only_where_a_lid_is_covered(monkeypatch):
    """A closed console window runs no exit handler, so the app start registers one with Windows.

    Without it the lid stays at "Do nothing" after the window of a service in a terminal is closed.
    """
    taken = []
    monkeypatch.setattr(keep_awake, "at_console_end", lambda callback: taken.append(callback) or True)
    monkeypatch.setattr(keep_awake, "_guarded", False)
    monkeypatch.setattr(keep_awake_lid, "SYSTEM", keep_awake_lid.NONE)
    keep_awake.guard_console_end()
    assert taken == []
    monkeypatch.setattr(keep_awake_lid, "SYSTEM", keep_awake_lid.LidCover(_FakeLid))
    keep_awake.guard_console_end()
    keep_awake.guard_console_end()
    assert len(taken) == 1
    stopped = []
    monkeypatch.setattr(keep_awake.KEEPER, "shutdown", lambda: stopped.append(True))
    taken[0]()
    assert stopped == [True]


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows console handler")
def test_windows_takes_the_console_end_handler():
    """A wrong argument type in the call leaves the closed window uncovered, and no fake shows it."""
    import ctypes

    from jacked.service import keep_awake_holds

    assert keep_awake_holds.at_console_end(lambda: None) is True
    routine = keep_awake_holds._console_handlers.pop()
    assert ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(routine, False)  # taken out again


def test_the_old_lid_values_are_stored_before_the_write():
    """A write that fails, or a process that dies in it, leaves the old values in the store.

    Stored after the write, a death between the two leaves the lid at "Do
    nothing" with nothing to put back. A write that failed is tried again at
    the next check: one error at the start must not leave the lid uncovered.
    """

    class Refuses(_FakeLid):
        refusing = True

        def write(self, scheme, mains, battery):
            if self.refusing:
                raise OSError(5, "access denied")
            super().write(scheme, mains, battery)

    lid, store = Refuses(), _Settings()
    cover = keep_awake_lid.LidCover(lambda: lid)
    assert cover.cover(store) is False
    assert json.loads(store.values[keep_awake_lid.LID_KEY]) == {"a": [1, 1]}
    lid.refusing = False
    assert cover.cover(store) is True and lid.sides == [0, 0]


def test_a_put_back_that_fails_keeps_the_stored_values_for_the_next_try():
    """A restore that forgets the values after one failed write leaves the lid at "Do nothing" for good."""

    class FailsOnce(_FakeLid):
        fail = False

        def write(self, scheme, mains, battery):
            if self.fail:
                self.fail = False
                raise OSError(5, "busy")
            super().write(scheme, mains, battery)

    lid, store = FailsOnce(), _Settings()
    cover = keep_awake_lid.LidCover(lambda: lid)
    assert cover.cover(store) is True and lid.sides == [0, 0]
    lid.fail = True
    cover.restore(store)
    assert lid.sides == [0, 0] and json.loads(store.values[keep_awake_lid.LID_KEY]) == {"a": [1, 1]}
    cover.restore(store)
    assert lid.sides == [1, 1] and store.values[keep_awake_lid.LID_KEY] == ""


@pytest.mark.parametrize(
    ("platform", "lid_switch", "changes", "kind"),
    [
        ("win32", True, True, "sleeps"),
        ("win32", False, False, "none"),
        ("darwin", True, False, "sleeps"),
        ("linux", True, False, "none"),
    ],
)
def test_the_lid_setting_is_changed_only_on_windows_with_a_lid(monkeypatch, platform, lid_switch, changes, kind):
    """``kind`` is what the status says when the setting is out of reach: a Windows laptop and a Mac still sleep."""

    class Backend:
        pass

    monkeypatch.setattr(keep_awake_lid, "WindowsLid", Backend)
    monkeypatch.setattr(keep_awake_lid, "has_lid", lambda: lid_switch)
    monkeypatch.setattr(sys, "platform", platform)
    assert isinstance(keep_awake_lid.system_backend(), Backend) is changes
    assert keep_awake_lid.LidCover(lambda: None).kind() == kind


class _FakeHold:
    def __init__(self, screen: bool) -> None:
        self.open = True

    def alive(self) -> bool:
        return self.open

    def close(self) -> None:
        self.open = False


@pytest.fixture
def keeper(monkeypatch):
    """A keeper that takes no real request, in place of the keeper of the process."""
    fake = keep_awake.Keeper(opener=_FakeHold, is_supported=lambda: True, keeps_screen=lambda: False)
    monkeypatch.setattr(keep_awake, "KEEPER", fake)
    yield fake
    fake.shutdown()


def test_only_the_keeper_of_the_service_reaches_the_real_lid_setting():
    """A keeper with its own opener is a test keeper: it gets the cover that does nothing."""
    assert keep_awake.Keeper()._lid is keep_awake_lid.SYSTEM
    assert keep_awake.Keeper(opener=_FakeHold)._lid is keep_awake_lid.NONE
    assert keep_awake_lid.NONE.kind() == "none" and keep_awake_lid.NONE.cover(_Settings()) is False


def test_the_keeper_covers_the_lid_with_the_hold_and_puts_it_back_at_each_end():
    """The lid setting outlives the process, so every end of the hold puts it back.

    The ends: the time passes, the service stops, a start finds no hold wanted
    (the service died with the lid covered), the user turns it off, and a
    start whose request the system refuses. The watch thread also runs
    ``check``, so the counts are of put-backs, which it adds none to here.
    """

    class Cover:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def kind(self):
            return "awake"

        def cover(self, db):
            self.calls.append("cover")
            return True

        def restore(self, db):
            self.calls.append("restore")

    clock = [datetime(2027, 1, 1, 12, tzinfo=timezone.utc)]
    cover, store = Cover(), _Settings()
    options = {"clock": lambda: clock[0], "is_supported": lambda: True, "keeps_screen": lambda: False, "lid": cover}
    lidded = keep_awake.Keeper(opener=_FakeHold, **options)
    state = lidded.turn_on(store, 30)
    assert state["lid"] == "awake" and keep_awake.NOTE_LID in state["note"]
    assert "cover" in cover.calls and "restore" not in cover.calls
    cover.calls.clear()
    lidded.check()  # each check covers again: the user may have chosen another power scheme
    assert "cover" in cover.calls and "restore" not in cover.calls
    clock[0] += timedelta(minutes=31)
    lidded.check()
    assert cover.calls.count("restore") == 1
    lidded.turn_on(store, None)
    lidded.shutdown()
    assert cover.calls.count("restore") == 2
    store.set_setting(keep_awake.SETTING_KEY, "")
    lidded.resume(store)
    assert cover.calls.count("restore") == 3
    lidded.turn_off(store)
    assert cover.calls.count("restore") == 4
    lidded.shutdown()

    def refuse(screen):
        raise OSError("no")

    cover.calls.clear()
    store.set_setting(keep_awake.SETTING_KEY, keep_awake.FOREVER)
    refused = keep_awake.Keeper(opener=refuse, **options)
    assert refused.resume(store)["active"] is False
    assert cover.calls == ["restore"]
    refused.shutdown()


def test_a_lid_setting_that_windows_keeps_is_shown_as_still_sleeping():
    """Where a policy holds the lid close action, the status does not say that a closed lid is safe.

    The value is also not stored and written again at each check of the watch.
    """

    class Kept(_FakeLid):
        def write(self, scheme, mains, battery):
            self.calls.append("write")

    lid, store = Kept(), _Settings()
    keeper = keep_awake.Keeper(
        opener=_FakeHold,
        is_supported=lambda: True,
        keeps_screen=lambda: False,
        lid=keep_awake_lid.LidCover(lambda: lid),
    )
    try:
        state = keeper.turn_on(store, None)
        assert (state["active"], state["lid"]) == (True, "sleeps")
        assert keep_awake.NOTE_LID_SLEEPS in state["note"] and keep_awake.NOTE_LID not in state["note"]
        keeper.check()
        assert lid.calls.count("write") == 1
    finally:
        keeper.shutdown()


def test_a_timed_hold_ends_by_itself_with_nobody_asking():
    """The watch thread drops the hold at its end time. Without it a timed hold lasts until the service stops."""
    import threading

    closed = threading.Event()

    class Hold(_FakeHold):
        def close(self) -> None:
            super().close()
            closed.set()

    start = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
    reads = []

    def clock() -> datetime:
        reads.append(1)  # the first read sets the end time, each later read is past it
        return start if len(reads) == 1 else start + timedelta(minutes=2)

    timed = keep_awake.Keeper(opener=Hold, clock=clock, is_supported=lambda: True, keeps_screen=lambda: False)
    assert timed.turn_on(None, 1)["active"] is True
    assert closed.wait(5), "the watch thread never ended the hold"
    assert timed.status()["active"] is False


def test_a_dashboard_that_another_app_hosts_takes_no_hold_and_keeps_the_stored_state(monkeypatch):
    """A hosted dashboard refuses the change and has no tray, so a hold that it took could not be turned off."""

    class Store:
        value = keep_awake.FOREVER

        def get_setting(self, key):
            return self.value

        def set_setting(self, key, value):
            self.value = value

    monkeypatch.setattr("jacked.hosted._hosted", True)
    store = Store()
    state = keep_awake.Keeper(opener=_FakeHold, keeps_screen=lambda: False).resume(store)
    assert (state["supported"], state["active"], store.value) == (False, False, keep_awake.FOREVER)


def _client(host: str = "127.0.0.1"):
    from starlette.testclient import TestClient

    from jacked.api.main import app

    return TestClient(app, client=(host, 50000))


def test_the_host_turns_it_on_for_a_time_and_off(keeper):
    with _client() as client:
        on = client.post("/api/keep-awake", json={"minutes": 90})
        assert on.status_code == 200, on.text
        ends = datetime.fromisoformat(on.json()["until"])
        assert timedelta(minutes=89) < ends - datetime.now(timezone.utc) <= timedelta(minutes=90)
        assert client.get("/api/keep-awake").json()["active"] is True
        assert client.get("/api/menubar-summary").json()["keep_awake"]["active"] is True
        assert client.post("/api/keep-awake").json()["until"] is None  # no minutes: until turned off
        off = client.delete("/api/keep-awake")
        assert off.status_code == 200 and off.json()["active"] is False
        assert client.post("/api/keep-awake", json={"minutes": keep_awake.MAX_MINUTES + 1}).status_code == 422
        assert client.post("/api/keep-awake", json={"minute": 60}).status_code == 422  # a mistyped field is not "no end"


def test_a_remote_browser_cannot_change_it_while_remote_access_is_off(keeper):
    with _client("100.64.0.9") as client:
        refused = client.post("/api/keep-awake", json={"minutes": 60}, headers={"host": "100.64.0.1:8321"})
        assert refused.status_code == 403, refused.text
        assert client.delete("/api/keep-awake", headers={"host": "100.64.0.1:8321"}).status_code == 403
    assert keeper.status()["active"] is False


def test_a_system_that_refuses_answers_an_error_and_stores_nothing(monkeypatch):
    def refuse(screen):
        raise OSError("no")

    fake = keep_awake.Keeper(opener=refuse, is_supported=lambda: True, keeps_screen=lambda: False)
    monkeypatch.setattr(keep_awake, "KEEPER", fake)
    with _client() as client:
        answer = client.post("/api/keep-awake", json={"minutes": 60})
        assert answer.status_code == 500 and answer.json()["error"]["code"] == "KEEP_AWAKE_FAILED"
        assert client.app.state.db.get_setting(keep_awake.SETTING_KEY) in (None, "")
        assert client.get("/api/keep-awake").json()["error"] == keep_awake.FAILED_TEXT


def test_the_app_takes_the_stored_hold_again_and_drops_it_at_stop(keeper, monkeypatch):
    """A service that restarts (an upgrade) keeps the computer awake; one that stops does not.

    Each start also guards the console end, or a closed terminal window leaves the lid covered.
    """
    guards = []
    monkeypatch.setattr(keep_awake, "guard_console_end", lambda: guards.append(True))
    with _client() as client:
        client.post("/api/keep-awake", json={"minutes": 60})
        stored = client.app.state.db.get_setting(keep_awake.SETTING_KEY)
    assert keeper.status()["active"] is False, "the hold outlived the app"
    assert stored
    with _client() as client:
        assert client.app.state.db.get_setting(keep_awake.SETTING_KEY) == stored
        assert client.get("/api/keep-awake").json()["active"] is True
    assert guards == [True, True]
