"""Keep Awake: the request reaches the real operating system, and only the host may change it.

The rules of the keeper itself (times, the stored state, a lost hold) are
doctests of ``jacked.service.keep_awake``. The tests here are the ones a fake
cannot give:

- the Windows call and the macOS program really hold the system awake, read
  back from the system itself;
- the routes refuse a remote browser and never take a real request in a test;
- the app takes the stored hold again when it starts and drops it when it stops.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from jacked.service import keep_awake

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


def _lid_action_by_powercfg() -> tuple[int, int]:
    out = subprocess.run(
        ["powercfg", "/qh", "SCHEME_CURRENT", "SUB_BUTTONS", "LIDACTION"], capture_output=True, text=True, timeout=30
    ).stdout
    mains, battery = (int(line.rsplit(" ", 1)[-1], 16) for line in out.splitlines() if "Power Setting Index" in line)
    return mains, battery


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows lid close action")
def test_the_windows_lid_setting_reads_and_writes_what_powercfg_shows():
    """The calls behind the lid cover reach the real setting, and change nothing here.

    The rules of the cover are doctests over a fake. A fake cannot show a
    wrong GUID or a wrong argument type, which would leave every Windows
    laptop asleep under a closed lid. The write puts back the value it read,
    so a test that dies half-way leaves the computer as it was.
    """
    import uuid

    from jacked.service.keep_awake_lid import WindowsLid

    lid = WindowsLid()
    scheme = lid.active()
    active = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=30).stdout
    assert scheme in active.lower()
    found = lid.read(scheme)
    assert found == _lid_action_by_powercfg()
    lid.write(scheme, *found)
    assert lid.read(scheme) == found
    with pytest.raises(FileNotFoundError):  # how the restore knows that a scheme is gone
        lid.read(str(uuid.uuid4()))


def test_a_lid_cover_writes_nothing_while_another_jacked_server_holds_the_lid_lock(tmp_path, monkeypatch):
    """Two jacked servers share the stored lid values, and only one may change them at a time.

    Without the lock, one server clears the stored values just after the
    other stored them: the lid stays at "Do nothing" and nothing can put it
    back. The other server is the lock held here, as a second process holds it.
    """
    from jacked.credentials.lease import FileSwitchLease
    from jacked.service import keep_awake_lid

    class Store:
        db_path = str(tmp_path / "jacked.db")
        values: dict = {}

        def get_setting(self, key):
            return self.values.get(key)

        def set_setting(self, key, value):
            self.values[key] = value

    class Lid:
        sides = [1, 1]

        def active(self):
            return "a"

        def read(self, scheme):
            return tuple(self.sides)

        def write(self, scheme, mains, battery):
            self.sides = [mains, battery]

        def apply(self, scheme):
            pass

    monkeypatch.setattr(keep_awake_lid, "_LOCK_WAIT", 0.1)
    store, lid = Store(), Lid()
    cover = keep_awake_lid.LidCover(lambda: lid)
    with FileSwitchLease(tmp_path.joinpath(*keep_awake_lid._LOCK_PATH)).acquire() as held:
        assert held
        assert cover.cover(store) is False
        assert lid.sides == [1, 1] and store.values == {}
    assert cover.cover(store) is True and lid.sides == [0, 0]
    cover.restore(store)
    assert lid.sides == [1, 1] and store.values[keep_awake_lid.LID_KEY] == ""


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


def test_the_app_takes_the_stored_hold_again_and_drops_it_at_stop(keeper):
    """A service that restarts (an upgrade) keeps the computer awake; one that stops does not."""
    with _client() as client:
        client.post("/api/keep-awake", json={"minutes": 60})
        stored = client.app.state.db.get_setting(keep_awake.SETTING_KEY)
    assert keeper.status()["active"] is False, "the hold outlived the app"
    assert stored
    with _client() as client:
        assert client.app.state.db.get_setting(keep_awake.SETTING_KEY) == stored
        assert client.get("/api/keep-awake").json()["active"] is True
