"""``jacked tests cap``: the settings env cap touches only its own key, and uninstall takes back only its own value.

settings.json holds the user's other env values (one feature flag on the
machine that motivated this), hooks and permissions. The cap must add and
remove only PYTEST_XDIST_AUTO_NUM_WORKERS, must not leave an empty env, and
``jacked uninstall`` must remove the value that ``cap on`` wrote and never a
value the user set by hand.
"""

from __future__ import annotations

import json

from click.testing import CliRunner

from jacked.cli import main
from jacked.testdiet.cap import release_cap, set_cap
from jacked.testdiet.turn import WORKERS


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_cap_adds_and_removes_only_its_own_env_key(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"env": {"FLAG": "1"}, "hooks": {"Stop": []}}), encoding="utf-8")
    assert set_cap(path, 6) is None
    assert _read(path) == {"env": {"FLAG": "1", WORKERS: "6"}, "hooks": {"Stop": []}}
    assert set_cap(path, None) == "6"
    assert _read(path) == {"env": {"FLAG": "1"}, "hooks": {"Stop": []}}

    path.write_text(json.dumps({"env": {WORKERS: "4"}}), encoding="utf-8")
    set_cap(path, None)
    assert _read(path) == {}  # no empty env left behind


def test_uninstall_takes_back_the_cap_it_wrote_and_never_the_users(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"env": {WORKERS: "5"}}), encoding="utf-8")
    assert release_cap(path) is False  # set by hand: jacked never wrote it
    assert _read(path) == {"env": {WORKERS: "5"}}
    set_cap(path, 3)
    assert release_cap(path) is True
    assert _read(path) == {}


def test_cap_command_writes_the_home_settings():
    runner = CliRunner()
    assert "capped at 3 workers" in runner.invoke(main, ["tests", "cap", "on", "--workers", "3"]).output
    assert "capped at 3 workers" in runner.invoke(main, ["tests", "cap", "status"]).output
    assert "not capped" in runner.invoke(main, ["tests", "cap", "off"]).output
