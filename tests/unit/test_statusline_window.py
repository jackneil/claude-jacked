"""The statusline's context segment names the window Claude Code compacts at.

Defect covered: the payload's percent counts against the auto-compact window,
but the segment printed the model's full size beside it ("16% (62k/1.0M)").
Every test renders against a tmp home and a tmp project.
"""

import doctest
import json
import re

import pytest

from jacked import statusline, statusline_window

NOW = 1750000000.0
ENV_WINDOW = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_WINDOW, raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (tmp_path / "home" / ".claude").mkdir(parents=True)
    (tmp_path / "repo" / ".claude").mkdir(parents=True)
    return tmp_path / "home"


def _ctx(home, tokens, percent, model="claude-haiku-5-5", output=4):
    """The rendered context segment without its color codes."""
    payload = {
        "model": {"id": model},
        "workspace": {"project_dir": str(home.parent / "repo")},
        "context_window": {
            "used_percentage": percent,
            "context_window_size": 1_000_000,
            "current_usage": {
                "input_tokens": 2,
                "output_tokens": output,
                "cache_creation_input_tokens": tokens - 2,
                "cache_read_input_tokens": 0,
            },
        },
    }
    line = statusline.render(payload, home=str(home), now=NOW)
    return re.sub(r"\x1b\[[\d;]*m", "", line)


def _settings(folder, data, name="settings.json"):
    (folder / ".claude" / name).write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    "tokens,percent,expected",
    [
        (62127, 16, "ctx 16% (62k/400k)"),  # window on auto
        (62133, 41, "ctx 41% (62k/150k)"),  # --autocompact 150k
        (62126, 25, "ctx 25% (62k/250k)"),  # modelSettings 250000
        (61526, 31, "ctx 31% (62k/200k)"),  # autoCompactWindow 200000
        (61535, 34, "ctx 34% (62k/180k)"),  # CLAUDE_CODE_AUTO_COMPACT_WINDOW=180k
        (62128, 6, "ctx 6% (62k/1.0M)"),  # autoCompactEnabled false
    ],
)
def test_live_captures_name_the_real_window_without_any_setting(
    home, tokens, percent, expected
):
    """Payload numbers captured from Claude Code 2.1.357 on 2026-12-23. The
    launch flag and managed settings are invisible to a statusline, so the
    payload alone must be enough."""
    assert _ctx(home, tokens, percent) == expected


def test_output_tokens_are_not_part_of_the_percent(home):
    """Counting them would read 16% of 94k as a 600k window."""
    assert _ctx(home, 62127, 16, output=32000) == "ctx 16% (94k/400k)"


# 62k is 16% of 380k, of 390k and of 400k: only the settings can tell them apart.
TOP_380 = {"autoCompactWindow": 380000}
TOP_390 = {"autoCompactWindow": 390000}
MODEL_380 = {"modelSettings": {"claude-haiku-5-5": {"autoCompactWindow": 380000}}}
MODEL_AUTO = {"modelSettings": {"claude-haiku-5-5": {"autoCompactWindow": "auto"}}}


@pytest.mark.parametrize(
    "env,local,project,user,expected",
    [
        (None, {}, {}, TOP_380, "380k"),
        (None, {}, {}, {**TOP_390, **MODEL_380}, "380k"),
        (None, {}, {}, {**TOP_380, **MODEL_AUTO}, "400k"),
        (None, {}, TOP_390, MODEL_380, "390k"),
        (None, TOP_380, TOP_390, TOP_390, "380k"),
        ("380k", TOP_390, {}, {}, "380k"),
        ("auto", {}, {}, TOP_380, "380k"),  # not a size, so Claude Code ignores it
    ],
)
def test_only_the_strongest_setting_can_name_the_window(
    home, monkeypatch, env, local, project, user, expected
):
    if env:
        monkeypatch.setenv(ENV_WINDOW, env)
    _settings(home.parent / "repo", local, "settings.local.json")
    _settings(home.parent / "repo", project)
    _settings(home, user)
    assert _ctx(home, 62127, 16) == f"ctx 16% (62k/{expected})"


def test_a_scoped_config_folder_replaces_the_home_settings(home, monkeypatch, tmp_path):
    _settings(home, TOP_390)
    (tmp_path / "settings.json").write_text(json.dumps(TOP_380), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert _ctx(home, 62127, 16) == "ctx 16% (62k/380k)"


@pytest.mark.parametrize("switch", ["setting", "environment"])
def test_with_compaction_off_a_saved_window_is_ignored(home, monkeypatch, switch):
    """40k is 4% of the saved 900k and of the full 1M."""
    _settings(home, {"autoCompactWindow": 900000, "autoCompactEnabled": switch != "setting"})
    if switch == "environment":
        monkeypatch.setenv("DISABLE_AUTO_COMPACT", "1")
    assert _ctx(home, 40000, 4) == "ctx 4% (40k/1.0M)"


def test_another_models_window_is_not_borrowed(home):
    _settings(home, {"modelSettings": {"claude-haiku-5": {"autoCompactWindow": 380000}}})
    assert _ctx(home, 62127, 16) == "ctx 16% (62k/400k)"


def test_a_setting_the_payload_contradicts_is_not_shown(home):
    """`claude --autocompact 150k` over a saved 400k: the session uses 150k."""
    _settings(home, {"autoCompactWindow": 400000})
    assert _ctx(home, 62133, 41) == "ctx 41% (62k/150k)"


def test_a_context_past_its_window_never_invents_a_size(home):
    """The percent stops at 100, so it no longer says how large the window is."""
    assert _ctx(home, 450000, 100) == "ctx 100% (450k)"
    _settings(home, {"autoCompactWindow": 400000})
    assert _ctx(home, 450000, 100) == "ctx 100% (450k/400k)"


def test_two_equally_round_windows_are_not_guessed_between(home):
    """14k is 3% of 400k and of 500k, and nothing says which."""
    assert _ctx(home, 13600, 3) == "ctx 3% (14k)"


def test_an_absurd_token_count_keeps_the_rest_of_the_line(home):
    assert _ctx(home, 10**400, 16) == "ctx 16%"


@pytest.mark.parametrize(
    "text",
    ["{not json", "[]", '{"modelSettings": [], "autoCompactWindow": "auto"}',
     '{"modelSettings": {"claude-haiku-5-5": 7}, "autoCompactWindow": true}'],
)
def test_unusable_settings_fall_back_to_the_payload(home, text):
    (home / ".claude" / "settings.json").write_text(text, encoding="utf-8")
    assert _ctx(home, 62127, 16) == "ctx 16% (62k/400k)"


def test_statusline_window_doctests_run():
    results = doctest.testmod(statusline_window)
    assert results.attempted > 0
    assert results.failed == 0
