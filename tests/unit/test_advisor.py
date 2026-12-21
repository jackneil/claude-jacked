"""Exercise the advisory decision at the CLI boundary without any live logins."""

import json
import time
from unittest.mock import Mock

import click
import pytest
from click.testing import CliRunner

from jacked.advisor import command, runner
from jacked.cli import main


def _invoke(*args, brief=None):
    result = CliRunner().invoke(main, ["advisor", *args], input=brief)
    assert result.exit_code == 0, (result.output, result.exception)
    return json.loads(result.output)


def _row(provider, account_id, used):
    stamp = time.time() - 20
    return {
        "id": account_id,
        "email": "private@example.org",
        "provider": provider,
        "is_active": 1,
        "validation_status": "valid",
        "cached_usage_5h": 8 if provider == "claude" else None,
        "cached_usage_7d": used,
        "cached_5h_read_at": stamp,
        "cached_7d_read_at": stamp,
        "usage_cached_at": int(stamp),
        "cached_usage_raw": json.dumps(
            {
                **(
                    {"source": "grok_usage"}
                    if provider == "grok"
                    else {"five_hour": {"utilization": 8}}
                ),
                "seven_day": {"utilization": used},
            }
        ),
    }


@pytest.fixture
def fleet(monkeypatch):
    monkeypatch.delenv("JACKED_ADVISOR_CHILD", raising=False)
    for provider in ("CLAUDE", "GROK"):
        for tier in ("QUICK", "DEEP"):
            monkeypatch.delenv(f"JACKED_ADVISOR_{provider}_{tier}_MODEL", raising=False)
    rows = {"claude": _row("claude", 1, 50), "grok": _row("grok", 2, 20)}
    monkeypatch.setattr(command, "selected_row", rows.get)
    monkeypatch.setattr(command, "matches_login", lambda row: True)
    monkeypatch.setattr(command, "find_bin", lambda name: f"/cli/{name}")
    run = Mock(return_value="Check the recovery path.")
    monkeypatch.setattr(runner, "run_advisor", run)
    return rows, run


def test_preview_balances_usage_and_never_contacts_a_model(fleet):
    rows, run = fleet
    preview = _invoke("--from", "agy", "--lens", "cto")
    assert preview["status"] == "ready" and preview["provider"] == "grok"
    assert "private@" not in json.dumps(preview)
    rows["grok"] = _row("grok", 2, 52)
    assert _invoke("--from", "agy", "--lens", "cto")["provider"] == "claude"
    assert _invoke("--from", "agy", "--lens", "ideas")["provider"] == "grok"
    rows["grok"] = _row("grok", 2, 94)
    assert _invoke("--from", "codex")["provider"] == "claude"
    run.assert_not_called()


def test_one_independent_opinion_with_the_requested_lens(fleet):
    _, run = fleet
    reply = _invoke(
        "--from",
        "grok",
        "--lens",
        "human-factors",
        "--tier",
        "deep",
        "--ask",
        brief="Can a distracted user recover?",
    )
    assert reply["status"] == "ok" and reply["advice"] == run.return_value
    run.assert_called_once()
    binary, provider, tier, prompt = run.call_args.args
    assert (binary, provider, tier) == ("/cli/claude", "claude", "deep")
    assert "distracted user" in prompt and "human factors" in prompt.lower()


def test_pin_never_bypasses_quota_self_or_missing_cli(fleet, monkeypatch):
    rows, run = fleet
    rows["grok"] = _row("grok", 2, 100)
    for target in ("grok", "codex"):
        result = _invoke("--from", "codex", "--provider", target, "--ask", brief="x")
        assert result["status"] == "skipped" and result["provider"] is None
    monkeypatch.setattr(command, "find_bin", lambda name: None)
    assert _invoke("--from", "agy", "--ask", brief="x")["status"] == "skipped"
    run.assert_not_called()


def test_login_or_quota_change_before_dispatch_stops_call(fleet, monkeypatch):
    rows, run = fleet
    monkeypatch.setattr(command, "matches_login", Mock(side_effect=[True, False]))
    args = ("--from", "claude", "--provider", "grok", "--ask")
    assert _invoke(*args, brief="x")["status"] == "skipped"
    monkeypatch.setattr(command, "matches_login", lambda row: True)
    for changed in (_row("grok", 99, 15), _row("grok", 2, 94)):
        monkeypatch.setattr(
            command, "selected_row", Mock(side_effect=[rows["grok"], changed])
        )
        assert _invoke(*args, brief="x")["status"] == "skipped"
    run.assert_not_called()


def test_no_cascade_after_error_or_nested_request(fleet, monkeypatch):
    _, run = fleet
    run.side_effect = runner.AdvisorError("Advisor unavailable")
    assert _invoke("--from", "codex", "--ask", brief="x")["status"] == "error"
    monkeypatch.setenv("JACKED_ADVISOR_CHILD", "1")
    assert _invoke("--from", "codex", "--ask", brief="x")["status"] == "skipped"
    run.assert_called_once()


def test_empty_or_oversized_questions_stay_local(fleet, monkeypatch):
    _, run = fleet
    for brief in ("  ", "x" * 4001):
        result = CliRunner().invoke(
            main, ["advisor", "--from", "agy", "--ask"], input=brief
        )
        assert result.exit_code != 0
    monkeypatch.setattr("sys.stdin", None)
    with pytest.raises(click.UsageError, match="Pipe"):
        command._read_brief()
    run.assert_not_called()
